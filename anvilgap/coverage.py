from collections import Counter

from .verdicts import OUTCOMES


class Coverage:
    """A monotonically growing observation of the prefix the sweep consumed."""

    def __init__(self):
        self.counts = Counter(dict.fromkeys(OUTCOMES, 0))
        self.findings = []
        self.edition_blocks = Counter()
        self.next_block = 0
        self.first_edition = None
        self.last_edition = None

    def append(self, results, edition):
        for result in results:
            outcome = result["outcome"]
            self.counts[outcome] += 1
            if outcome != "matched" and len(self.findings) < 48:
                self.findings.append({**result, "edition": edition})
        self.next_block += len(results)
        self.edition_blocks[edition] += len(results)
        if self.first_edition is None:
            self.first_edition = edition
        self.last_edition = edition
        while len(self.edition_blocks) > 12:
            del self.edition_blocks[min(self.edition_blocks)]

    def public(self):
        counted = sum(self.edition_blocks.values())
        return {
            "checked": self.next_block, "outcomes": dict(self.counts),
            "findings": list(self.findings),
            "omitted_findings": self.next_block - self.counts["matched"] - len(self.findings),
            "first_edition": self.first_edition, "last_edition": self.last_edition,
            "recent_edition_blocks": dict(self.edition_blocks), "older_edition_blocks": self.next_block - counted,
        }
