"""How strong each NBA team is, from this season's final scores only. No prices.

Each game says how much better one team was that day, home court included. The ratings are the numbers that fit all
those margins best, pulled toward zero so that a few games cannot make a team look great.
"""
from __future__ import annotations

from datetime import datetime
from math import erf, sqrt

PULL = 6.0              # how strongly ratings are pulled toward average
BIGGEST = 22            # a 40 point win says little more than a 22 point one
USUAL_MISS = 12.5       # points a result usually differs from the rating's guess
MIN_GAMES = 8


def _solve(matrix, values):
    """Plain elimination; the matrix is small and well behaved because of PULL."""
    size, rows = len(values), [row[:] + [value] for row, value in zip(matrix, values)]
    for i in range(size):
        best = max(range(i, size), key=lambda r: abs(rows[r][i]))
        rows[i], rows[best] = rows[best], rows[i]
        for r in range(i + 1, size):
            share = rows[r][i] / rows[i][i]
            if share:
                rows[r] = [a - share * b for a, b in zip(rows[r], rows[i])]
    out = [0.0] * size
    for i in reversed(range(size)):
        out[i] = (rows[i][size] - sum(rows[i][j] * out[j] for j in range(i + 1, size))) / rows[i][i]
    return out


def ratings(games, before: datetime):
    """games: (tip, away, home, away points, home points). Returns ({team: rating}, home edge, {team: games})."""
    day = before.date().isoformat()
    past = [g for g in games if g[0][:10] < day]
    teams = sorted({g[1] for g in past} | {g[2] for g in past})
    at, count, size = {team: i for i, team in enumerate(teams)}, dict.fromkeys(teams, 0), len(teams) + 1
    matrix, values = [[0.0] * size for _ in range(size)], [0.0] * size
    for i in range(size):
        matrix[i][i] = PULL if i < size - 1 else .5
    for _, away, home, away_points, home_points in past:
        margin, row = max(-BIGGEST, min(BIGGEST, home_points - away_points)), {at[home]: 1, at[away]: -1, size - 1: 1}
        for i, a in row.items():
            values[i] += a * margin
            for j, b in row.items():
                matrix[i][j] += a * b
        count[away] += 1
        count[home] += 1
    solved = _solve(matrix, values)
    return dict(zip(teams, solved)), solved[-1], count


def win_chances(games, away, home, tip: datetime):
    """{team: chance to win} for one game, or None while either team has too few results."""
    rating, edge, count = ratings(games, tip)
    if min(count.get(away, 0), count.get(home, 0)) < MIN_GAMES:
        return None
    chance = .5 * (1 + erf((rating[home] - rating[away] + edge) / USUAL_MISS / sqrt(2)))
    return {home: chance, away: 1 - chance}
