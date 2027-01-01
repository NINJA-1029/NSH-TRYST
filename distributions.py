"""Generalized inverse CDF. All random inputs are external, including mixtures."""

import json
from functools import lru_cache
import numpy as np
from scipy import special as sp
from scipy.stats import truncnorm
from data.validate_dataset import validate_dist


def validate(d, lag=False):
    errors = validate_dist(d, "lag" if lag else "duration", lag)
    if errors:
        raise ValueError(errors[0])


def shapes(p):
    v = (p["m"] - p["a"]) / (p["b"] - p["a"])
    w = p.get("lambda", 4)
    return 1 + w * v, 1 + w * (1 - v)


def empirical(p):
    v = np.asarray(p["values"])
    w = np.array(p.get("weights") or np.ones(len(v)), dtype=float)
    ix = v.argsort()
    return v[ix], w[ix] / w.sum(), p.get("bandwidth", 0)


def cdf(d, x):
    t, p = d["type"], d["params"]
    y = np.maximum(0.0, x - p.get("shift", 0))
    if t in ("mpert", "triangular"):
        a, m, b = p["a"], p["m"], p["b"]
        if a == b:
            z = (x >= b) * 1.0
        elif t == "mpert":
            z = sp.betainc(*shapes(p), np.clip((x - a) / (b - a), 0, 1))
        else:
            r = np.clip(x, a, b)
            z = np.where(
                r < m,
                (r - a) ** 2 / max(m - a, 1e-20) / (b - a),
                1 - (b - r) ** 2 / max(b - m, 1e-20) / (b - a),
            )
    elif t == "lognormal":
        z = sp.ndtr((np.log(np.maximum(y, 1e-300)) - p["mu"]) / p["sigma"])
    elif t == "weibull":
        z = -np.expm1(-((y / p["scale"]) ** p["k"]))
    elif t == "gamma":
        z = sp.gammainc(p["shape"], y / p["scale"])
    elif t == "trunc_normal":
        m, s = p["mean"], p["std"]
        l, h = sp.ndtr((p["low"] - m) / s), sp.ndtr((p["high"] - m) / s)
        if h - l > 1e-9:
            z = np.clip((sp.ndtr((x - m) / s) - l) / (h - l), 0, 1)
        else:
            z = (
                truncnorm.cdf(
                    x, (p["low"] - m) / s, (p["high"] - m) / s, loc=m, scale=s
                )
                if p["low"] < p["high"]
                else (x >= p["low"]) * 1.0
            )
    elif t == "empirical":
        vals, w, h = empirical(p)
        z = sum(b * (sp.ndtr((x - a) / h) if h else (x >= a)) for a, b in zip(vals, w))
    else:
        z = sum(c["weight"] * cdf(c["dist"], x) for c in p["components"])
    lo, hi = d.get("bounds") or (0, np.inf)
    return np.where(x < lo, 0, np.where(x >= hi, 1, z))


def quantile(d, u):
    u = np.clip(np.asarray(u, float), 1e-14, 1 - 1e-14)
    t, p = d["type"], d["params"]
    shift = p.get("shift", 0)
    if t in ("mpert", "triangular"):
        a, m, b = p["a"], p["m"], p["b"]
        if a == b:
            x = u * 0 + a
        elif t == "mpert":
            x = a + (b - a) * sp.betaincinv(*shapes(p), u)
        else:
            x = np.where(
                u <= (m - a) / (b - a),
                a + np.sqrt(u * (b - a) * (m - a)),
                b - np.sqrt((1 - u) * (b - a) * (b - m)),
            )
    elif t == "lognormal":
        x = shift + np.exp(p["mu"] + p["sigma"] * sp.ndtri(u))
    elif t == "weibull":
        x = shift + p["scale"] * (-np.log1p(-u)) ** (1 / p["k"])
    elif t == "gamma":
        x = shift + p["scale"] * sp.gammaincinv(p["shape"], u)
    elif t == "trunc_normal":
        m, s = p["mean"], p["std"]
        x = (
            truncnorm.ppf(u, (p["low"] - m) / s, (p["high"] - m) / s, loc=m, scale=s)
            if p["low"] < p["high"]
            else u * 0 + p["low"]
        )
    elif t == "empirical" and not p.get("bandwidth"):
        v, w, _ = empirical(p)
        x = v[np.searchsorted(w.cumsum(), u).clip(max=len(v) - 1)]
    else:
        upper = 128.0
        while cdf(d, np.array(upper)) < u.max() and upper < 1e15:
            upper *= 2
        l, x = np.zeros_like(u), np.full_like(u, upper)
        for _ in range(42):
            mid = (l + x) / 2
            left = cdf(d, mid) >= u
            l, x = np.where(left, l, mid), np.where(left, mid, x)
        x = np.round(x, 8)
    return np.clip(x, *(d.get("bounds") or (0, np.inf)))


@lru_cache(8192)
def summarize(key):
    d = json.loads(key)
    p, t = d["params"], d["type"]
    q = quantile(d, [0.05, 0.5, 0.75, 0.90, 0.95, 0.98, 0.995])
    if not d.get("bounds") and t in ("mpert", "triangular"):
        w = p.get("lambda", 4) if t == "mpert" else 1
        mean = (p["a"] + w * p["m"] + p["b"]) / (2 + w)
    elif t == "empirical" and not p.get("bandwidth"):
        v, w, _ = empirical(p)
        mean = w @ np.clip(v, *(d.get("bounds") or (0, np.inf)))
    elif t == "mixture" and not d.get("bounds"):
        mean = sum(c["weight"] * stats(c["dist"])[0] for c in p["components"])
    elif t == "trunc_normal" and not d.get("bounds") and p["low"] != p["high"]:
        m, s = p["mean"], p["std"]
        mean = truncnorm.mean((p["low"] - m) / s, (p["high"] - m) / s, loc=m, scale=s)
    elif t in ("gamma", "lognormal", "weibull", "empirical"):
        lo, hi = d.get("bounds") or (0, np.inf)
        shift = p.get("shift", 0)

        def excess(b):
            if np.isinf(b):
                return 0.0
            y = max(0, b - shift)
            if t == "empirical":
                v, w, h = empirical(p)
                z = (v - b) / h
                return w @ (
                    (v - b) * sp.ndtr(z) + h * np.exp(-z * z / 2) / np.sqrt(2 * np.pi)
                )
            if t == "lognormal":
                s = p["sigma"]
                z = (p["mu"] - np.log(max(y, 1e-300))) / s
                return (
                    shift
                    - b
                    + y
                    + np.exp(p["mu"] + s * s / 2) * sp.ndtr(z + s)
                    - y * sp.ndtr(z)
                )
            k = p.get("k", 1)
            a = p.get("shape", 1)
            z = (y / p["scale"]) ** k
            return (
                shift
                - b
                + y
                + p["scale"]
                * sp.gamma(a + 1 / k)
                / sp.gamma(a)
                * sp.gammaincc(a + 1 / k, z)
                - y * sp.gammaincc(a, z)
            )

        mean = lo + excess(lo) - excess(hi)
    else:
        mean = quantile(d, (np.arange(4096) + 0.5) / 4096).mean()
    return tuple(map(float, [mean, *q]))


def stats(d):
    return summarize(json.dumps(d, sort_keys=True))
