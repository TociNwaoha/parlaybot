"""The frame every dashboard page shares: fonts, styles, app bar, footer and script."""
from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import quote

ASSETS = Path(__file__).with_name('assets')
CSS = (ASSETS / 'dashboard.css').read_text(encoding='utf-8')
SCRIPT = (ASSETS / 'dashboard.js').read_text(encoding='utf-8')

# The sport on screen. The stylesheet keys its accent colour on `code`; only basketball has data today.
SPORT = {'code': 'nba', 'league': 'NBA', 'name': 'Basketball'}

NAV = [('Today', '/'), ('Lines', '/lines'), ('Prop board', '/leg-board'), ('Parlays', '/parlays'),
       ('Performance', '/performance'), ('Light purple', '/light-purple'), ('Purple test', '/purple-test'), ('Runs', '/runs'),
       ('Agents', '/agents'), ('Strategies', '/strategies')]
FONTS = ('<link rel=preconnect href="https://fonts.googleapis.com"><link rel=preconnect href="https://fonts.gstatic.com" crossorigin>'
         '<link rel=stylesheet href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700&family=Inter:wght@400;500;600;700&display=swap">')
BALL = ('<circle r=14 fill="#ef7a35"/><path d="M-14 0H14M0-14V14M-10-10Q-3 0-10 10M10-10Q3 0 10 10" fill=none stroke="#4a1d08" stroke-width=1.8 />')

ICON = '<link rel=icon href="data:image/svg+xml,' + quote(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-15 -15 30 30">{BALL}</svg>'.replace('fill=none', 'fill="none"').replace('stroke-width=1.8', 'stroke-width="1.8"').replace('r=14', 'r="14"')) + '">'


def esc(value):
    return html.escape(str(value), quote=True)


def header(info=None, active='Today'):
    info = info or {}
    mode, csrf = info.get('mode'), info.get('csrf')
    # Paper results are the only ones there are until live trading is on.
    where = lambda name, url: url + '?mode=paper' if name == 'Performance' and mode == 'PAPER' else url
    links = ''.join(f'<a href="{where(name, url)}"' + (' aria-current="page"' if active == name else '') + f'>{esc(name)}</a>' for name, url in NAV)
    chip = ''
    if mode:
        live = mode == 'LIVE'
        words = f"Strategy A live · ${info.get('stake', 0):g}" if live else 'Paper mode'
        note = 'Strategies B and C stay on paper' if live else 'No real money is being bet'
        chip = f'<span class="chip{" live" if live else ""}" title="{esc(note)}"><span class=dot></span>{esc(words)}</span>'
    form = (f'<form method="post" action="/run" data-confirm="Uses AI credits. Start?"><input type="hidden" name="csrf" value="{esc(csrf)}">'
            '<button class="btn-primary" type="submit">Run now</button></form>') if csrf else ''
    return ('<a class=skip href="#main">Skip to content</a><header class=bar><div class=wrap><a class=brand href="/"><svg class=mark viewBox="-15 -15 30 30" aria-hidden=true>' + BALL
            + '</svg>Parlaybot</a><nav class=tabs aria-label="Sections">' + links + f'</nav><div class=status>{chip}{form}</div></div></header>')


def document(title, main, info=None, active='', refresh=0, css=CSS):
    """A whole page. `main` is trusted HTML that includes the <main> element; `refresh` is in seconds."""
    return ('<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">'
            '<meta name=theme-color content="#0b191d">' + ICON
            + (f'<noscript><meta http-equiv=refresh content={int(refresh)}></noscript>' if refresh else '') + FONTS
            + f'<title>{esc(title)} · Parlaybot</title><style>{css}</style>'
            + "<script data-app>document.documentElement.classList.add('enter')</script></head>"
            + f'<body data-sport={SPORT["code"]}' + (f' data-refresh={int(refresh)}' if refresh else '') + '>'
            + header(info, active) + main.replace('<main', '<main id=main', 1)
            + '<footer class="wrap foot-note"><p>A research project. No strategy here has been shown to make a profit, '
              'and prices shown are market prices, not recommendations.</p></footer>'
            + f'<script data-app>{SCRIPT}</script></body></html>')
