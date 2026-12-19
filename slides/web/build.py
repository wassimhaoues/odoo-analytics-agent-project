"""Puts the fonts and the base CSS inside the page, so it opens without Internet: python3 build.py trial"""
import base64, pathlib, sys
d = pathlib.Path(__file__).parent; n = sys.argv[1]
font = lambda name, f: "@font-face{font-family:'%s Variable';font-weight:200 900;src:url(data:font/woff2;base64,%s) format('woff2')}" % (name, base64.b64encode((d / 'fonts' / f).read_bytes()).decode())
s = (d / f'{n}.src.html').read_text()
s = s.replace('/*FONTS*/', font('Bricolage Grotesque', 'bricolage-grotesque-latin-wght-normal.woff2') + font('Figtree', 'figtree-latin-wght-normal.woff2')).replace('/*BASE*/', (d / 'viewport-base.css').read_text())
(d / f'{n}.html').write_text(s); print(len(s) // 1024, 'KB')
