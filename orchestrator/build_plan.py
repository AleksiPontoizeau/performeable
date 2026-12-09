"""Read feature order, implementation briefs and acceptance criteria from the manifesto."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    title: str
    brief: str
    criterion: str


@dataclass(frozen=True)
class Plan:
    feature: str
    title: str
    contract: str
    feature_brief: str
    done: str
    previous: str | None
    steps: list[Step]

    def render(self):
        sections = [f"# {self.feature}. {self.title}", self.feature_brief]
        for n, step in enumerate(self.steps, 1):
            sections.extend(
                [
                    f"## Step {n}. {step.title}",
                    step.brief,
                    f"Eval · {step.criterion}",
                    f"Test · {self.test(n)}",
                ]
            )
        sections.append(f"Feature acceptance · {self.done}")
        return "\n\n".join(sections) + "\n"

    def test(self, n):
        return f"tests/performeable/{self.feature}-{n}.test.ts"


def blocks(text, pattern):
    matches = list(re.finditer(pattern, text, re.M))
    return [
        (
            m[1],
            m[2],
            text[
                m.end() : matches[i + 1].start() if i + 1 < len(matches) else None
            ].strip(),
        )
        for i, m in enumerate(matches)
    ]


def acceptance(body):
    m = re.search(r"(?im)^Done when:[ \t]*(.+?(?:\n(?!\s*\n|Report:|#)[^\n]+)*)$", body)
    if not m or not m[1].strip():
        raise ValueError(
            "The manifesto needs a nonempty Done when for each feature and brief."
        )
    return " ".join(m[1].split())


def make_plan(text, requested):
    features = re.search(r"(?im)^## [^\n]*\bfeatures\b[^\n]*$", text)
    if not features:
        raise ValueError("Missing Features section in docs/MANIFESTO.md.")
    section = re.split(r"(?m)^## ", text[features.end() :], maxsplit=1)[0]
    items = blocks(section, r"^### ([\w-]+)\. ([^\n]+)$")
    ids = [row[0].casefold() for row in items]
    if ids.count(requested.casefold()) != 1:
        raise ValueError(
            f"Unknown or ambiguous feature {requested}. Available: {', '.join(i[0] for i in items)}"
        )
    i = ids.index(requested.casefold())
    feature, title, body = items[i]
    done = acceptance(body)
    briefs = blocks(text, r"^### ([\w-]+) / Task \d+: ([^\n]+)$")
    steps = [Step(t, b, acceptance(b)) for key, t, b in briefs if key == feature]
    return Plan(
        feature,
        title,
        text[: features.start()].strip(),
        body,
        done,
        items[i - 1][0] if i else None,
        steps or [Step(title, body, done)],
    )
