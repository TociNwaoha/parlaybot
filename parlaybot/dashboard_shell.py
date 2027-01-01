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

NAV = [('Today', '/'), ('Strategies', '/strategies'), ('Parlays', '/parlays'), ('Results', '/performance'),
       ('Lines', '/lines'), ('Prop board', '/leg-board'), ('Tests', '/light-purple')]
# Ideas taken off the main pages. Their pages, code and history stay; delete a name here to bring one back.
RETIRED = {'D', 'council', 'purple', 'hit count'}
PICKERS = {'rules': 'Daily picks', 'extra': 'Generated', 'single': 'Old AI picks', 'council': 'Council'}      # parlays.variant in plain words
PAGE_OF = {'Purple': 'purple', 'AI agents': 'council'}      # pages that belong to one of those ideas
# Pages that share one menu item, in the order of the links under their heading.
GROUPS = {'Prop board': [('Prop board', '/leg-board'), ('Players', '/player')],
          'Tests': [('Light purple', '/light-purple'), ('Purple', '/purple-test')],
          'Strategies': [('Strategies', '/strategies'), ('AI agents', '/agents'), ('Run history', '/runs')]}
INTRO = {'Strategies': 'Three sets of rules for building parlays. Open one to see how it picks, its picks for today, and to generate more. None of them has been shown to make money.',
         'Players': 'Look up any player’s recent games, and see who has changed lately.',
         'Prop board': 'Tonight’s player props, what they cost, and how often each player has cleared that number lately.',
         'Parlays': 'Every parlay the bot has put together, when it picked it, and how it turned out. Almost all of them are practice.',
         'Results': 'Money won and lost on the parlays that were bet, on paper or for real. The Light purple test is counted under Tests.',
         'Light purple': 'A practice run of one prop rule. It “buys” single props on paper until 200 have finished, then passes or fails.',
         'Purple': 'This test never started because it needed a paid stats key. Light purple replaced it.',
         'Run history': 'Each time parlays were made, newest first. Runs that made none are not saved, so they are missing here.'}
FONTS = ('<link rel=preconnect href="https://fonts.googleapis.com"><link rel=preconnect href="https://fonts.gstatic.com" crossorigin>'
         '<link rel=stylesheet href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700&family=Inter:wght@400;500;600;700&display=swap">')
BALL = ('<circle r=14 fill="#ef7a35"/><path d="M-14 0H14M0-14V14M-10-10Q-3 0-10 10M10-10Q3 0 10 10" fill=none stroke="#4a1d08" stroke-width=1.8 />')

ICON = '<link rel=icon href="data:image/svg+xml,' + quote(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-15 -15 30 30">{BALL}</svg>'.replace('fill=none', 'fill="none"').replace('stroke-width=1.8', 'stroke-width="1.8"').replace('r=14', 'r="14"')) + '">'


def esc(value):
    return html.escape(str(value), quote=True)


def subnav(title):
    """Links to the other pages under the same menu item, or nothing."""
    for group in GROUPS.values():
        group = [(name, url) for name, url in group if PAGE_OF.get(name) not in RETIRED or name == title]
        if len(group) > 1 and any(name == title for name, _ in group):
            return '<nav class=seg aria-label="In this section">' + ''.join(
                f'<a href="{url}"' + (' aria-current=page' if name == title else '') + f'>{esc(name)}</a>' for name, url in group) + '</nav>'
    return ''


def header(info=None, active='Today'):
    info = info or {}
    active = next((menu for menu, group in GROUPS.items() if any(name == active for name, _ in group)), active)
    mode = info.get('mode')
    # Paper results are the only ones there are until live trading is on.
    where = lambda name, url: url + '?mode=paper' if name == 'Results' and mode == 'PAPER' else url
    links = ''.join(f'<a href="{where(name, url)}"' + (' aria-current="page"' if active == name else '') + f'>{esc(name)}</a>' for name, url in NAV)
    chip = ''
    if mode:
        live = mode == 'LIVE'
        words = f"Strategy A live · ${info.get('stake', 0):g}" if live else 'Paper mode'
        note = 'Strategies B and C stay on paper' if live else 'No real money is being bet'
        chip = f'<span class="chip{" live" if live else ""}" title="{esc(note)}"><span class=dot></span>{esc(words)}</span>'
    return ('<a class=skip href="#main">Skip to content</a><header class=bar><div class=wrap><a class=brand href="/"><svg class=mark viewBox="-15 -15 30 30" aria-hidden=true>' + BALL
            + '</svg>Parlaybot</a><nav class=tabs aria-label="Sections">' + links + f'</nav><div class=status>{chip}</div></div></header>')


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
