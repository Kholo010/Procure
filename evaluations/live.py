"""Explicit live evaluation using only public synthetic text. Never imported by pytest."""

import json
import sys
from pathlib import Path

from langchain_openai import ChatOpenAI

from tenderpilot.agents.contracts import ChatReasoning
from tenderpilot.bootstrap import DocumentSettings, DraftSettings


def main() -> int:
    model = DraftSettings().tenderpilot_chat_model
    key = DocumentSettings().openai_api_key
    if sys.argv[1:] != ["--live"] or not key or not model:
        sys.stderr.write("Requires --live and configured OpenAI model and key.\n")
        return 2
    brain = ChatReasoning(ChatOpenAI(model=model, api_key=key, max_retries=0, timeout=25))
    cases = json.loads(Path(__file__).with_name("live.json").read_text())
    correct = 0
    for i, case in enumerate(cases):
        try:
            result = brain.evaluate(
                {
                    "objective": "Extract the stated obligation and classify its mandatory status.",
                    "title": case["title"],
                    "notice": {"description": case["notice"]},
                    "profile": {"industry": "Passenger transport"},
                    "documents": {},
                }
            )
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(
                f"Stopped on {type(exc).__name__} after {i} responses. No aggregate score.\n"
            )
            return 1
        correct += int(
            len(result.criteria) == 1
            and result.criteria[0].source == "description"
            and result.criteria[0].quote == case["notice"]
            and result.criteria[0].mandatory == case["mandatory"]
        )
    sys.stdout.write(json.dumps({"exact_quote_and_modality": correct, "cases": len(cases)}) + "\n")
    return int(correct != len(cases))


if __name__ == "__main__":
    sys.exit(main())
