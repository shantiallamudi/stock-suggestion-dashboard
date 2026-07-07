#!/usr/bin/env python3
"""Generate a standardized investment brief from aggregated stock JSON.

Usage:
    python stock_aggregator.py AAPL --out aapl.json && python generate_brief.py aapl.json
    python stock_aggregator.py AAPL | python generate_brief.py -

Requires Anthropic API credentials (ANTHROPIC_API_KEY or `ant auth login`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import anthropic

MODEL = "claude-opus-4-8"
SYSTEM_PROMPT_PATH = Path(__file__).parent / "prompts" / "investment_brief_system.md"


def generate_brief(client: anthropic.Anthropic, payload: dict) -> str:
    system_prompt = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")

    with client.messages.stream(
        model=MODEL,
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=[
            {
                "type": "text",
                "text": system_prompt,
                # the prompt is identical across tickers — cache it so repeated
                # runs only pay full input price for the per-ticker JSON
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False, sort_keys=True),
            }
        ],
    ) as stream:
        response = stream.get_final_message()

    if response.stop_reason == "refusal":
        raise RuntimeError("model declined the request (stop_reason=refusal)")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("brief was truncated (stop_reason=max_tokens)")

    return "".join(b.text for b in response.content if b.type == "text").strip()


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    source = sys.stdin if sys.argv[1] == "-" else open(sys.argv[1], encoding="utf-8")
    with source:
        payload = json.load(source)

    client = anthropic.Anthropic()
    try:
        print(generate_brief(client, payload))
    except TypeError as e:
        if "authentication method" not in str(e):
            raise
        print(
            "error: no Anthropic credentials found — set ANTHROPIC_API_KEY or run `ant auth login`",
            file=sys.stderr,
        )
        return 1
    except anthropic.APIStatusError as e:
        print(f"error: API request failed ({e.status_code}): {e.message}", file=sys.stderr)
        return 1
    except anthropic.APIConnectionError:
        print("error: could not reach the Anthropic API — check network/credentials", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
