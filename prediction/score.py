"""Turn a JEE Main percentile or mark into an estimated common rank.

NTA counted 15,38,468 unique candidates in JEE Main 2026. The common rank
is the share of those candidates ahead of a percentile. Marks use an
estimate table, because NTA does not publish one marks-to-percentile list.
250 marks is set so the estimate lands on rank 1,869, near percentile 99.88.

The college list uses the middle rank. The shown band runs from 25 percent
better to 5 percent wider, because one paper's marks can shift.
"""

APPEARED = 1_538_468

# Marks out of 300, then the estimated percentile.
MARKS_PERCENTILE = (
    (0, 0.0),
    (20, 40.0),
    (40, 60.0),
    (60, 75.0),
    (80, 85.0),
    (100, 90.0),
    (130, 94.0),
    (150, 96.2),
    (160, 97.0),
    (180, 98.2),
    (200, 99.0),
    (220, 99.5),
    (240, 99.8),
    (250, 99.878517),
    (260, 99.91),
    (270, 99.94),
    (280, 99.97),
    (290, 99.99),
    (300, 100.0),
)


def rank_from_percentile(percentile: float) -> int:
    if percentile >= 100:
        return 1
    rank = round((100 - percentile) / 100 * APPEARED)
    return max(1, rank)


def percentile_from_marks(marks: float) -> float:
    points = MARKS_PERCENTILE
    if marks <= points[0][0]:
        return points[0][1]
    if marks >= points[-1][0]:
        return points[-1][1]
    for (left_marks, left_percentile), (right_marks, right_percentile) in zip(points, points[1:]):
        if left_marks <= marks <= right_marks:
            span = right_marks - left_marks
            moved = (marks - left_marks) / span
            return left_percentile + (right_percentile - left_percentile) * moved
    return points[-1][1]


def rank_band(rank: int) -> tuple[int, int]:
    low = max(1, round(rank * 0.75))
    high = max(rank, round(rank * 1.05))
    return low, high


def estimate_percentile(percentile: float) -> dict:
    rank = rank_from_percentile(percentile)
    low, high = rank_band(rank)
    return {
        "source": "percentile",
        "marks": None,
        "percentile": round(float(percentile), 4),
        "rank": rank,
        "rank_low": low,
        "rank_high": high,
    }


def estimate_marks(marks: float) -> dict:
    percentile = percentile_from_marks(marks)
    estimate = estimate_percentile(percentile)
    estimate["source"] = "marks"
    estimate["marks"] = round(float(marks), 2)
    estimate["percentile"] = round(percentile, 6)
    return estimate
