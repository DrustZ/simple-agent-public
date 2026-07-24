import argparse

from dotenv import load_dotenv

from agent.core import make_agent


def _text(content) -> str:
    if isinstance(content, list):  # anthropic content blocks
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content or ""


def main():
    load_dotenv()

    parser = argparse.ArgumentParser(description="CLI Chat Agent")
    parser.add_argument(
        "--model",
        default="anthropic:claude-sonnet-5",
        help="Model string, e.g. openai:gpt-4o, anthropic:claude-opus-4-8, "
             "google_genai:gemini-2.5-flash",
    )
    parser.add_argument(
        "--system",
        default=None,
        help="Custom system prompt (default: corpus-search playbook)",
    )
    parser.add_argument(
        "--quiet", action="store_true",
        help="Hide the live tool-call trace",
    )
    args = parser.parse_args()

    agent = make_agent(args.model, args.system)
    messages = []

    print("MedAI QMS search agent. Type 'quit' to exit.\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not user_input:
            continue
        if user_input.lower() in ("quit", "exit"):
            break

        messages.append({"role": "user", "content": user_input})
        result = None
        for chunk in agent.stream({"messages": messages},
                                  config={"recursion_limit": 80},
                                  stream_mode="updates"):
            for _node, payload in (chunk or {}).items():
                msgs = (payload or {}).get("messages") or []
                for msg in msgs if isinstance(msgs, list) else [msgs]:
                    if not args.quiet:
                        for tc in getattr(msg, "tool_calls", None) or []:
                            cleaned = {k: v for k, v in (tc.get("args") or {}).items()
                                       if v is not None}
                            print(f"  [tool] {tc['name']}({cleaned})")
                if isinstance(msgs, list) and msgs:
                    result = msgs[-1]

        print(f"\nAssistant: {_text(getattr(result, 'content', None))}\n")
        messages.append({"role": "assistant",
                         "content": _text(getattr(result, "content", None))})


if __name__ == "__main__":
    main()
