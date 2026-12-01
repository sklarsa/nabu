"""Answer-length and tool-use check for the bot's LLM settings, text only (no audio).

  docker compose -f server/compose.yml run --rm odysseus python tune.py [odysseus.toml]

Same model, prompt, extra fields and tools as bot.py; prints per question: words, est. speech
seconds (words / 2.5), tool calls, latency, answer."""
import asyncio
import json
import sys
import time

from openai import AsyncOpenAI

from datetime import datetime, timezone

from bot import load_config, system_prompt
from tools import Tools

QUESTIONS = [
    ["Who won the 1986 World Cup?", "Who was their captain?"],
    ["What's the weather in Lisbon tomorrow?"],
    ["How do black holes form?"],
    ["Give me a recipe for pancakes."],
    ["What's a good name for a cat?"],
    ["Explain how a transistor works."],
    ["Should I learn Rust or Go?"],
    ["Tell me a joke."],
    ["What's the latest news about SpaceX?"],
    ["How much does a Raspberry Pi 5 cost?"],
    ["When is the next full moon?"],
    ["What time is it in Tokyo?"],
    ["Who is the current prime minister of the United Kingdom?"],
    ["How tall is the Eiffel Tower?"],
]

SCHEMA = [
    {"type": "function", "function": {"name": "web_search", "description": "Search the web. Returns title, URL and snippet for the top results.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "what to search for."}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "read_page", "description": "Read the main text of a page that web_search returned.",
     "parameters": {"type": "object", "properties": {"url": {"type": "string", "description": "a URL from a web_search result."}}, "required": ["url"]}}},
]


async def ask(client, L, tools, messages):
    calls = []
    for _ in range(6):
        r = await client.chat.completions.create(model=L["model"], max_tokens=L["max_tokens"],
                                                 messages=messages, tools=SCHEMA, **L.get("extra", {}))  # as Pipecat passes it
        m = r.choices[0].message
        messages.append(m.model_dump(exclude_none=True))
        if not m.tool_calls:
            return m.content or "", calls
        for tc in m.tool_calls:
            args = json.loads(tc.function.arguments)
            calls.append(f"{tc.function.name}({next(iter(args.values()), '')})"[:70])
            out = await getattr(tools, tc.function.name)(**args)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": out})
    return "(tool loop limit)", calls


async def main(path):
    cfg = load_config(path)
    L, S = cfg["llm"], cfg["search"]
    client = AsyncOpenAI(api_key=L["key"], base_url=L["url"])
    words = []
    for convo in QUESTIONS:
        tools = Tools(S["url"], S.get("proxy"), S.get("results", 5))
        messages = [{"role": "system", "content": system_prompt(cfg, datetime.now(timezone.utc))}]
        for q in convo:
            tools.new_turn()
            messages.append({"role": "user", "content": q})
            t = time.monotonic()
            text, calls = await ask(client, L, tools, messages)
            n = len(text.split())
            words.append(n)
            print(f"[{n:2d}w ~{n / 2.5:4.1f}s {time.monotonic() - t:4.1f}s] {q}\n    {text}\n    tools: {calls}")
    print(f"\nmean {sum(words) / len(words):.0f} words, max {max(words)}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "/app/odysseus.toml"))
