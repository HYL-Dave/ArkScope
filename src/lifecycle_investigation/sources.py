"""Verify and split previously captured passages for historical receipts."""

import hashlib
import re


def source_passages(source_id, source):
    text = source["text"]
    if hashlib.sha256(text.encode()).hexdigest() != source["text_sha256"]:
        raise ValueError("source_integrity")
    result = []
    for match in re.finditer(r"[^\n]+", text):
        start, end = match.span()
        while start < end:
            stop = min(start + 2000, end)
            if stop < end:
                boundary = text.rfind(" ", start + 1000, stop)
                if boundary > start:
                    stop = boundary
            part = text[start:stop]
            if part.strip():
                digest = hashlib.sha256(part.encode()).hexdigest()
                result.append({"passage_id": f"{source_id}:p{len(result) + 1}", "source_id": source_id,
                    "start_char": start, "end_char": stop, "text_sha256": digest, "text": part})
            start = stop
    return result
