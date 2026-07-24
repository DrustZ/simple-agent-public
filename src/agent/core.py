from langchain.chat_models import init_chat_model
from deepagents import create_deep_agent

from agent.prompts import SEARCH_SYSTEM_PROMPT
from agent.tools import CORE_TOOLS


def make_agent(
    model_str: str = "anthropic:claude-sonnet-5",
    system_prompt: str | None = None,
):
    """Create the corpus-search deep agent.

    Args:
        model_str: Provider and model in "provider:model" format.
                   Examples: "openai:gpt-4o", "anthropic:claude-sonnet-5",
                   "google_genai:gemini-2.5-flash". Search/tool loops run well on
                   Sonnet-class models; use "anthropic:claude-opus-4-8" for
                   synthesis-heavy walkthroughs.
        system_prompt: Optional override; defaults to the corpus-search prompt
                   (playbook + citation contract) in agent.prompts.

    Returns:
        A compiled LangGraph agent supporting .invoke(), .stream(), .astream().
    """
    model = init_chat_model(model_str)
    return create_deep_agent(
        model=model,
        tools=CORE_TOOLS,
        system_prompt=system_prompt or SEARCH_SYSTEM_PROMPT,
    )
