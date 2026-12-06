"""Hosted vision grading. Only called for tasks that explicitly require semantic grading."""

import base64
import json
import os
from urllib.request import Request, urlopen


def grade(prompt, schema, images, model):
    key = os.environ.get("PERF_JUDGE_KEY")
    if not key:
        raise ValueError(
            "This task requires a visual judge. Configure the GitHub Actions judge secret."
        )
    parts = [{"type": "input_text", "text": prompt}]
    for path in images:
        parts.append(
            {
                "type": "input_image",
                "image_url": "data:image/png;base64,"
                + base64.b64encode(path.read_bytes()).decode(),
            }
        )
    payload = {
        "model": model or "gpt-6.2-sol",
        "store": False,
        "input": [{"role": "user", "content": parts}],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "scores",
                "schema": schema,
                "strict": True,
            }
        },
        "max_output_tokens": 1200,
    }
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=100) as response:
        reply = json.load(response)
    answer = next(
        item["text"]
        for msg in reply["output"]
        for item in msg.get("content", [])
        if item["type"] == "output_text"
    )
    return json.loads(answer)
