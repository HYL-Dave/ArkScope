"""Shared local byte allowances for model and agent-tool payloads.

These are not provider token limits. Reasoning and final answers each have an
independent allowance; protocol and persistence envelopes add their own headroom.
"""

MAX_MODEL_PAYLOAD_BYTES = 100 * 1024 * 1024
MODEL_RECORD_BYTES = 2 * MAX_MODEL_PAYLOAD_BYTES
# A raw answer can require six ASCII bytes per byte when nested as a JSON string.
MODEL_JSON_STRING_BYTES = 6 * MAX_MODEL_PAYLOAD_BYTES + 2
