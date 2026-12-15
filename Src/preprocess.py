"""Preprocessing of HMI continuum images (series hmi.ic_720s).

Raw FITS in, clean normalised float32 array out. Stages:
  1. load, flip 180 degrees (CROTA2 = 180), geometry from the header
  2. disc mask (r < 1, r in solar radii)
  3. clip negative raw values to 0
  4. median intensity in 100 rings of equal width in r
  5. polynomial of degree 4 in mu = sqrt(1 - r^2), fitted to rings with centre < 0.99
  6. divide every disc pixel by the model at its own mu (quiet Sun -> 1.0)
  7. clip to [0, 1.25] and divide by 1.25 (fixed scale, same for every image)
Off-disc pixels are exactly 0, never NaN.
"""
from typing import NamedTuple

import numpy as np
from astropy.io import fits

N_BINS = 100          # ring width 0.01 solar radii
FIT_RADIUS = 0.99     # rings with centre below this define the model
DEGREE = 4            # polynomial degree in mu
SCALE = 1.25          # flat values above this are clipped; output = flat / SCALE


class Preprocessed(NamedTuple):
    image: np.ndarray      # float32, 0 off-disc, normalised on-disc
    disc: np.ndarray       # bool, True where r < 1
    cx: float              # centre after the flip, 0-based pixels
    cy: float
    R: float               # solar radius in pixels
    coef: np.ndarray       # polynomial coefficients, highest power first
    n_clipped: int         # disc pixels above SCALE before clipping


def load_hmi(path):
    """Return (raw float32 array, header) from an HMI FITS file."""
    with fits.open(path) as hdul:
        hdu = hdul[1] if hdul[0].data is None else hdul[0]
        raw = hdu.data.astype(np.float32)        # float32: MPS cannot use float64
        hdr = hdu.header
    return raw, hdr


def ring_medians(r_d, I_d, n_bins=N_BINS):
    """Median of I_d in rings of equal width in r. Returns (medians, pixel counts).

    Sorts the pixels by ring once, then takes slices: much faster than
    testing 'idx == k' over 11 million pixels for each of the 100 rings.
    """
    idx = (r_d * n_bins).astype(int)             # ring number of every pixel
    order = np.argsort(idx, kind="stable")
    I_sorted = I_d[order]
    counts = np.bincount(idx, minlength=n_bins)
    bounds = np.concatenate([[0], np.cumsum(counts)])
    med = np.array([np.median(I_sorted[bounds[k]:bounds[k + 1]]) for k in range(n_bins)])
    return med, counts


def preprocess_hmi(path):
    raw, hdr = load_hmi(path)

    # --- geometry ---
    img = np.rot90(raw, 2)                       # 180 degrees, lossless
    side = img.shape[0]                          # 4096
    R = hdr["RSUN_OBS"] / hdr["CDELT1"]          # radius in pixels
    cx = (side - 1) - (hdr["CRPIX1"] - 1)        # centre moves with the flip
    cy = (side - 1) - (hdr["CRPIX2"] - 1)

    # distance from centre in solar radii (broadcasting, no big coordinate grids)
    x = np.arange(side)
    r = np.sqrt(((x - cx) ** 2)[None, :] + ((x - cy) ** 2)[:, None]) / R
    disc = r < 1

    r_d = r[disc]
    I_d = img[disc]
    if np.isnan(I_d).any():
        raise ValueError(f"{path}: NaN inside the disc mask, check geometry")
    I_d = np.clip(I_d, 0, None)                  # negatives are calibration artefacts

    # --- limb-darkening model from ring medians ---
    med, counts = ring_medians(r_d, I_d)
    edges = np.linspace(0, 1, N_BINS + 1)
    centres = 0.5 * (edges[:-1] + edges[1:])
    mu_rings = np.sqrt(1 - centres ** 2)
    use = centres < FIT_RADIUS
    coef = np.polyfit(mu_rings[use], med[use], DEGREE)

    # --- flat-field: divide by the model at each pixel's own mu ---
    mu_d = np.sqrt(1 - r_d ** 2)
    model_d = np.polyval(coef, mu_d)
    if model_d.min() <= 0:
        raise ValueError(f"{path}: model reaches {model_d.min():.0f} <= 0 near the limb")
    flat_d = I_d / model_d

    # --- fixed-scale normalisation ---
    n_clipped = int((flat_d > SCALE).sum())
    out_d = np.clip(flat_d, 0, SCALE) / SCALE

    out = np.zeros(img.shape, dtype=np.float32)  # off-disc stays exactly 0
    out[disc] = out_d.astype(np.float32)
    return Preprocessed(out, disc, float(cx), float(cy), float(R), coef, n_clipped)
