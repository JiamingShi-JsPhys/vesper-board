"""Drawer 目录的本地检索。

语义尽量与 Drawer MCP / 网站一致：标题、描述、学科、课程、仓库、路径都参与；
这里额外给标题和课程更高权重，减少「搜索课程名却返回一堆同仓库条目」。
"""

from __future__ import annotations

import re

from .models import Catalog, Entry, LearningPath

_SPLIT = re.compile(r"[\s,，、;；/|]+")


def _tokens(query: str) -> list[str]:
    return [part for part in _SPLIT.split((query or "").strip().lower()) if part]


def score_entry(entry: Entry, terms: list[str]) -> int:
    title = entry.title.lower()
    course = entry.course.lower()
    subject = entry.subject.lower()
    description = entry.description.lower()
    repo = entry.repo.lower()
    path = entry.path.lower()
    haystack = " ".join((title, course, subject, description, repo, path))
    if not all(term in haystack for term in terms):
        return 0
    score = 0
    for term in terms:
        if title == term:
            score += 10
        elif course == term:
            score += 6
        elif term in title:
            score += 5
        elif term in course:
            score += 4
        elif term in subject:
            score += 3
        elif term in description:
            score += 2
        elif term in repo:
            score += 1
    return score


def search(catalog: Catalog, query: str, limit: int = 10) -> list[Entry]:
    terms = _tokens(query)
    if not terms:
        return []
    scored = [(score_entry(entry, terms), entry) for entry in catalog.entries]
    scored = [item for item in scored if item[0] > 0]
    scored.sort(key=lambda item: (-item[0], item[1].title.lower(), item[1].id))
    return [entry for _score, entry in scored[:max(0, int(limit))]]


def match_paths(catalog: Catalog, goal: str | None = None,
                limit: int = 10) -> list[LearningPath]:
    paths = list(catalog.learning_paths)
    if not goal:
        return paths[:max(0, int(limit))]
    terms = _tokens(goal)
    if not terms:
        return []

    def score(path: LearningPath) -> int:
        haystack = " ".join((path.title, path.title_zh, path.summary,
                             " ".join(path.keywords))).lower()
        return sum(1 for term in terms if term in haystack)

    ranked = [(score(path), path) for path in paths]
    ranked = [item for item in ranked if item[0] > 0]
    ranked.sort(key=lambda item: (-item[0], item[1].title.lower()))
    return [path for _score, path in ranked[:max(0, int(limit))]]
