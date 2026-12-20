# -*- coding: utf-8 -*-
"""Local QR-code SVG rendering (no external service, no third-party deps).

The symbol grid comes from ``qrcodegen`` — a vendored, single-file, MIT
licensed port of Project Nayuki's QR Code generator
(https://www.nayuki.io/page/qr-code-generator-library). This module only
adds an SVG writer on top of it.
"""
import qrcodegen


def qr_svg(data, scale=8, quiet=4):
    """Render ``data`` (URL string) to a standalone SVG document.

    ``scale`` is pixels per module; ``quiet`` is the quiet-zone margin in
    modules. Error correction level M is fine for a printed in-shop code.
    """
    q = qrcodegen.QrCode.encode_text(data, qrcodegen.QrCode.Ecc.MEDIUM)
    size = q.get_size()
    total = size + quiet * 2
    w = total * scale
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
        'viewBox="0 0 %d %d" shape-rendering="crispEdges">' % (w, w, w, w),
        '<rect width="100%%" height="100%%" fill="#fff"/>',
    ]
    rects = []
    for r in range(size):
        for c in range(size):
            if q.get_module(c, r):
                x = (c + quiet) * scale
                y = (r + quiet) * scale
                rects.append('<rect x="%d" y="%d" width="%d" height="%d"/>' % (x, y, scale, scale))
    parts.append('<g fill="#000">' + "".join(rects) + "</g>")
    parts.append("</svg>")
    return "".join(parts)
