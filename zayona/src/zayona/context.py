"""Build the model's context window from stored conversation history."""


class ContextTooLargeError(Exception):
    pass


def estimate_tokens(text: str) -> int:
    # No tokenizer available offline; ~3 chars/token is deliberately conservative.
    return len(text) // 3 + 4


def build_context(
    history: list[tuple[str, str]], system_prompt: str, num_ctx: int, max_tokens: int
) -> tuple[list[dict], int]:
    """Return (messages, dropped_count). Newest messages win; the latest message must fit."""
    remaining = num_ctx - max_tokens - 64 - estimate_tokens(system_prompt)
    if remaining <= 0:
        raise ContextTooLargeError(
            "num_ctx is too small for the system prompt plus max_tokens. Increase ZAYONA_NUM_CTX."
        )
    kept: list[tuple[str, str]] = []
    for role, content in reversed(history):
        cost = estimate_tokens(content)
        if cost > remaining:
            break  # stop at the first message that does not fit so history stays contiguous
        kept.append((role, content))
        remaining -= cost
    kept.reverse()
    if not kept:  # the newest message alone did not fit
        raise ContextTooLargeError(
            "Your message is too long for the model's context window. Shorten it or raise ZAYONA_NUM_CTX."
        )
    while kept and kept[0][0] != "user":
        kept.pop(0)  # never start mid-exchange with an orphaned assistant/tool reply
    messages = [{"role": "system", "content": system_prompt}]
    messages += [{"role": r, "content": c} for r, c in kept]
    return messages, len(history) - len(kept)
