# netslice/agent/llm.py

import os
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), ".env"))
except ImportError:
    pass

from google import genai

# Read configuration from environment variables
_API_KEY = os.environ.get("GEMINI_API_KEY", "")
MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview")

LLM_CONFIG = {
    "model": MODEL_NAME,
    "config": {
        "response_mime_type": "application/json",
        "temperature": 0.1,
        "max_output_tokens": 4096,
    },
}


def get_client() -> genai.Client:
    """Return a configured google.genai Client."""
    if not _API_KEY:
        raise RuntimeError(
            "GEMINI_API_KEY environment variable is not set. "
            "Export it before starting the agent: export GEMINI_API_KEY=your_key"
        )
    return genai.Client(api_key=_API_KEY)
