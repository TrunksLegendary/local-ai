"""Log every question's token counts, and add them up to show savings.

This log (data/usage.jsonl) stores the question itself only when it was sent to the paid
model, so it shows exactly what left this computer.
"""

import json
from datetime import datetime
from pathlib import Path

from .answer import LocalAnswer
from .cloud import CloudReply
from .config import Prices
from .saved import SavedAnswer


class UsageLog:
    def __init__(self, folder: Path):
        self.path = folder / "usage.jsonl"

    def record(
        self,
        question: str,
        local: LocalAnswer,
        reason: str,
        blocked: str,
        cloud: CloudReply | None,
    ) -> None:
        entry = {
            "local_input": local.input_tokens,
            "local_output": local.output_tokens,
            "reason": reason,
            "blocked": blocked,
            "escalated": cloud is not None,
        }
        if cloud:
            entry["sent"] = question
            entry["cloud_input"] = cloud.input_tokens
            entry["cloud_output"] = cloud.output_tokens
        self._write(entry)

    def record_reuse(self, answer: SavedAnswer) -> None:
        """Count the tokens that the first answer used, because they weren't needed again."""
        self._write(
            {
                "local_input": answer.input_tokens,
                "local_output": answer.output_tokens,
                "reason": "",
                "blocked": "",
                "escalated": False,
                "reused": True,
            }
        )

    def _write(self, entry: dict) -> None:
        entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), **entry}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        entries = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a line cut short by a crash
        return entries


def report(entries: list[dict], prices: Prices) -> str:
    if not entries:
        return "No questions logged yet."
    sent = [e for e in entries if e["escalated"]]
    kept = [e for e in entries if not e["escalated"]]
    reused = [e for e in kept if e.get("reused")]
    trusted = [e for e in kept if not e["reason"] and not e.get("reused")]
    held = [e for e in kept if e["reason"]]

    # Only trusted and reused local answers count as savings. A doubtful one may not have helped.
    saved_in = sum(e["local_input"] for e in trusted + reused)
    saved_out = sum(e["local_output"] for e in trusted + reused)
    paid_in = sum(e["cloud_input"] for e in sent)
    paid_out = sum(e["cloud_output"] for e in sent)

    lines = [
        f"Questions asked:              {len(entries)}",
        f"Answered by the local model:  {len(trusted)}",
        f"Reused a saved answer:        {len(reused)}",
        f"Wanted the paid model, held:  {len(held)}",
        f"Sent to the paid model:       {len(sent)}",
        "",
        f"Paid tokens avoided:          {saved_in:,} in, {saved_out:,} out",
        f"Paid tokens used:             {paid_in:,} in, {paid_out:,} out",
    ]
    if prices.input_per_million or prices.output_per_million:

        def cost(tokens_in: int, tokens_out: int) -> float:
            return (
                tokens_in * prices.input_per_million + tokens_out * prices.output_per_million
            ) / 1_000_000

        lines += [
            f"Estimated cost avoided:       ${cost(saved_in, saved_out):.4f}",
            f"Estimated cost paid:          ${cost(paid_in, paid_out):.4f}",
        ]
    lines += [
        "",
        "'Avoided' is an estimate: the tokens the local model used, as if a paid model",
        "had been given the same prompt, including the note passages. A reused answer",
        "counts the tokens it took the first time.",
    ]

    considered = [e for e in entries if e["reason"]]
    if considered:
        lines += ["", "Latest times the paid model was considered:"]
        for e in considered[-10:]:
            outcome = "SENT" if e["escalated"] else f"held: {e['blocked']}"
            lines.append(f"  {e['time'][:16].replace('T', ' ')}  {e['reason']}  ->  {outcome}")
    return "\n".join(lines)
