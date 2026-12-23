import time

from google.genai import types

from tools.brain import FALLBACK_MODEL, MODEL, client

SEARCH_PROMPT = (
    "Answer the user's question using up-to-date Google Search results. "
    "Be direct, accurate, and concise (1 to 3 sentences) so it sounds natural when spoken aloud."
)


def _print_sources(response) -> None:
    candidates = getattr(response, "candidates", None) or []
    metadata = getattr(candidates[0], "grounding_metadata", None) if candidates else None
    chunks = getattr(metadata, "grounding_chunks", None) or []
    printed = 0
    for chunk in chunks:
        web = getattr(chunk, "web", None)
        if web and getattr(web, "uri", None):
            title = getattr(web, "title", None) or web.uri
            print(f"  [Source] {title} -> {web.uri}")
            printed += 1
            if printed >= 3:
                break


def live_search(query: str) -> str:
    """Search the live web using Google Search and return a direct, up-to-date answer.

    Use this for live or recent facts: news, sports scores, current prices, release dates,
    documentation, or anything that may have changed recently.
    Do NOT use search_google unless the user explicitly asks to open Google in the browser.

    Args:
        query: The question or search query to look up on the live web.
    """
    attempts = [MODEL, FALLBACK_MODEL]
    for idx, model in enumerate(attempts):
        try:
            response = client.models.generate_content(
                model=model,
                contents=f"{SEARCH_PROMPT}\n\nQuestion: {query}",
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    thinking_config=types.ThinkingConfig(thinking_level="low"),
                ),
            )
            _print_sources(response)
            return response.text or "I searched the web, but couldn't find a clear answer."
        except Exception as err:
            busy = getattr(err, "code", None) in (429, 503) or any(c in str(err) for c in ("429", "503"))
            if not busy or idx == len(attempts) - 1:
                return f"Sorry, live web search failed: {err}"
            time.sleep(2)

    return "Sorry, live web search failed."


WEB_SEARCH = {"live_search": live_search}