"""Answer-length and tool-use check for the bot's LLM settings, text only (no audio).

  docker compose -f server/compose.yml run --rm nabu python tune.py [nabu.toml]

Same model, prompt, extra fields and tools as bot.py; prints per question: words, est. speech
seconds (words / 2.5), tool calls, latency, answer."""
import asyncio
import json
import sys
import time

from openai import AsyncOpenAI

from datetime import datetime, timezone

from bot import load_config, system_prompt
from plugins import build_registry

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
    # Built-in utility & fast info tool probes
    ["What is 350 Fahrenheit in Celsius?"],
    ["How many grams is one cup of flour?"],
    ["How many days until Christmas?"],
    ["What is 50 euros in dollars?"],
    ["What is Nvidia trading at?"],
    ["What is the top tech news right now?"],
    ["Define ephemeral."],
    ["What are the NBA scores today?"],
    ["When is high tide today and what's the water temperature?"],
    ["Set a 10 minute pasta timer.", "Cancel the pasta timer."],
    ["Add buy milk to my to-do list.", "What's on my to-do list?", "Check off buy milk from my to-do list."],
    ["Thanks, that is all, goodbye."],
]


async def ask(client, L, schema, tool_session, messages):
    calls = []
    req_kwargs = {"tools": schema} if schema else {}
    for _ in range(6):
        r = await client.chat.completions.create(model=L["model"], max_tokens=L["max_tokens"],
                                                 messages=messages, **req_kwargs, **L.get("extra", {}))  # as Pipecat passes it
        m = r.choices[0].message
        messages.append(m.model_dump(exclude_none=True))
        if not m.tool_calls:
            return m.content or "", calls
        for tc in m.tool_calls:
            args = json.loads(tc.function.arguments)
            calls.append(f"{tc.function.name}({next(iter(args.values()), '')})"[:70])
            out = await tool_session.call(tc.function.name, args)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": out})
    return "(tool loop limit)", calls


async def main(path):
    cfg = load_config(path)
    cfg = {**cfg, "db_path": ":memory:"}  # never touch real persistent timers during benchmark
    L = cfg["llm"]
    client = AsyncOpenAI(api_key=L["key"], base_url=L["url"])
    registry = await build_registry(cfg)
    schema = registry.openai_tools()
    words = []
    try:
        for convo in QUESTIONS:
            tool_session = registry.new_session()
            prompt = system_prompt(cfg, datetime.now(timezone.utc), registry.prompts)
            messages = [{"role": "system", "content": prompt}]
            for q in convo:
                tool_session.new_turn()
                messages.append({"role": "user", "content": q})
                t = time.monotonic()
                text, calls = await ask(client, L, schema, tool_session, messages)
                n = len(text.split())
                words.append(n)
                print(f"[{n:2d}w ~{n / 2.5:4.1f}s {time.monotonic() - t:4.1f}s] {q}\n    {text}\n    tools: {calls}")
        print(f"\nmean {sum(words) / len(words):.0f} words, max {max(words)}")
    finally:
        await registry.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "/app/nabu.toml"))
