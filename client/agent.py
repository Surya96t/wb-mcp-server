"""
World Bank MCP Agent Client
============================
Connects to the wb_docs_mcp FastMCP server via stdio transport,
sends user questions to Groq's LLM, and executes any tool calls
returned by the model in a multi-turn agentic loop.

Usage:
    python client/agent.py "What World Bank reports exist on climate resilience in Kenya?"
    python client/agent.py          # interactive mode
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from groq import Groq
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Load .env file if present — allows storing GROQ_API_KEY and GROQ_MODEL
# in a .env file instead of exporting them as shell environment variables.
load_dotenv()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")

# Model to use — override via GROQ_MODEL env var or .env file.
# Supported Groq models (all free tier, all support tool calling):
#   llama-3.3-70b-versatile  — best tool use, recommended (default)
#   llama-3.1-8b-instant     — faster, uses fewer tokens per day
#   llama3-70b-8192          — alternative 70B option
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

MAX_ITERATIONS = int(os.environ.get("MAX_ITERATIONS", "10"))
DEBUG = os.environ.get("DEBUG", "").lower() in ("1", "true", "yes")

SERVER_SCRIPT = Path(__file__).parent.parent / "server" / "wb_docs_mcp.py"

SYSTEM_PROMPT = """You are a research assistant specialising in World Bank documents and publications. You have access to MCP tools that query the World Bank Documents & Reports API. Always use the available tools to ground your answers in real data. When you have enough information to answer the user's question, provide a clear, well-structured final answer. Do not fabricate document titles or statistics.

MANDATORY WORKFLOW — always follow these steps in order:

STEP 1 — DISCOVERY: Before using any filter, call get_facets to find valid values.
  - If the query mentions a topic ('education', 'climate', 'health'), call
    get_facets(field='theme_exact') first to discover valid theme values.
    Note: 'topic_exact' does NOT work with get_facets — use 'theme_exact' instead.
  - If the query mentions a document type, call get_facets(field='docty_exact') first.
  - If the query is a pure discovery question ('what topics exist?', 'what languages?'),
    get_facets is the only tool you need — call it and return the results directly.

STEP 2 — SEARCH OR FILTER:
  - For regional queries ('Sub-Saharan Africa', 'East Asia', etc.), use search_documents
    with the region in the query field. NEVER pass a region as country in filter_documents.
  - For exact country queries ('Kenya', 'Brazil'), use filter_documents with country.
  - For date ranges, use filter_documents with start_date and end_date plus query for keywords.
  - Only use topic or document_type in filter_documents if you have the exact value from
    get_facets in Step 1. Never guess these values.

STEP 3 — FALLBACK: If any call returns 0 results, switch to search_documents with a
  shorter, simpler query. Do not retry with the same parameters.

SORTING: For queries asking for the 'most recent' document, always add
  sort_by='docdt' and sort_order='desc' to search_documents or filter_documents.
  This returns results sorted by date descending so the newest appears first.

LIMITS: Always keep rows at 5 or less. Use offset for pagination.
"""

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mcp_tool_to_groq_function(tool) -> dict:
    """Convert an MCP tool definition into a Groq/OpenAI function spec."""
    # FastMCP wraps parameters inside an 'input' property with nested schema
    raw_schema = tool.inputSchema or {}
    properties = {}
    required = []

    # Handle FastMCP's wrapping: {"type":"object","properties":{"input":{...}}}
    top_props = raw_schema.get("properties", {})
    if "input" in top_props and "properties" in top_props["input"]:
        inner = top_props["input"]
        properties = inner.get("properties", {})
        required = inner.get("required", [])
    else:
        properties = top_props
        required = raw_schema.get("required", [])

    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _parse_tool_arguments(raw_args: str | dict, tool_name: str) -> dict:
    """
    Parse tool call arguments from the LLM and re-wrap them for FastMCP 3.

    Flow:
      - The LLM receives a flat schema: {"query": "...", "rows": 5}
      - The LLM sends flat args:        {"query": "...", "rows": 5}
      - FastMCP 3 expects wrapped args: {"input": {"query": "...", "rows": 5}}

    So we always wrap the parsed args under an 'input' key before passing
    them to session.call_tool(), unless they are already wrapped.
    """
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError:
            args = {}
    else:
        args = raw_args

    # If already wrapped under 'input', leave as-is
    if list(args.keys()) == ["input"] and isinstance(args["input"], dict):
        return args

    # Coerce string integers to int — some models pass rows/offset as "5" not 5
    int_fields = {"rows", "offset"}
    for field in int_fields:
        if field in args and isinstance(args[field], str):
            try:
                args[field] = int(args[field])
            except ValueError:
                pass

    # Otherwise wrap for FastMCP 3
    return {"input": args}



def _truncate_tool_result(raw: str, max_chars: int = 4000) -> str:
    """
    Truncate tool results before adding them to the LLM conversation history.

    Large results (e.g. 50 documents with full abstracts) can easily exceed
    Groq's free-tier token limit of 12,000 TPM when accumulated across
    multiple iterations. We truncate abstracts to 150 chars and cap the
    total result at max_chars to keep the history manageable while still
    giving the LLM enough information to reason and answer.
    """
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        # Not JSON — truncate raw string directly
        return raw[:max_chars] + ("..." if len(raw) > max_chars else "")

    # For search/filter results: trim abstracts on each document
    if "documents" in data and isinstance(data["documents"], list):
        for doc in data["documents"]:
            if "abstracts" in doc and isinstance(doc["abstracts"], dict):
                text = doc["abstracts"].get("cdata!", "")
                doc["abstracts"] = {"cdata!": text[:150] + "..." if len(text) > 150 else text}

    # For facet results: keep only top 30 values to avoid flooding history
    if "facets" in data and isinstance(data["facets"], dict):
        for field, values in data["facets"].items():
            if isinstance(values, list) and len(values) > 30:
                data["facets"][field] = values[:30]

    result = json.dumps(data)
    if len(result) > max_chars:
        result = result[:max_chars] + "...[truncated]"
    return result


# ---------------------------------------------------------------------------
# Main agent loop
# ---------------------------------------------------------------------------


async def run_agent(user_question: str) -> None:
    if not GROQ_API_KEY:
        print(
            "ERROR: GROQ_API_KEY environment variable is not set.\n"
            "Get a free key at https://console.groq.com and run:\n"
            "    export GROQ_API_KEY=your_key_here",
            file=sys.stderr,
        )
        sys.exit(1)

    groq_client = Groq(api_key=GROQ_API_KEY)

    server_params = StdioServerParameters(
        command="python",
        args=[str(SERVER_SCRIPT)],
        env=None,
    )

    print(f"Starting MCP server from: {SERVER_SCRIPT}")
    print(f"Using model: {GROQ_MODEL}\n")
    print(f"Question: {user_question}\n")
    print("─" * 60)

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # Fetch available tools and convert to Groq function format
            tools_response = await session.list_tools()
            groq_tools = [_mcp_tool_to_groq_function(t) for t in tools_response.tools]
            tool_map = {t.name: t for t in tools_response.tools}

            print(f"Tools available: {[t.name for t in tools_response.tools]}\n")

            # Initialise conversation history
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_question},
            ]

            # ----------------------------------------------------------------
            # Agentic loop
            # ----------------------------------------------------------------
            for iteration in range(MAX_ITERATIONS):
                print(f"[Iteration {iteration + 1}] Calling LLM...")

                if DEBUG:
                    print("\n--- FULL MESSAGE HISTORY ---")
                    for i, msg in enumerate(messages):
                        role = msg["role"].upper()
                        content_preview = str(msg.get("content", ""))[:200]
                        has_tool_calls = bool(msg.get("tool_calls"))
                        print(f"  [{i}] {role}: {content_preview}{'...' if len(str(msg.get('content',''))) > 200 else ''}")
                        if has_tool_calls:
                            for tc in msg["tool_calls"]:
                                print(f"       tool_call → {tc['function']['name']}({tc['function']['arguments'][:100]})")
                    print(f"  Total messages in history: {len(messages)}")
                    print("----------------------------\n")

                try:
                    response = groq_client.chat.completions.create(
                        model=GROQ_MODEL,
                        messages=messages,
                        tools=groq_tools,
                        tool_choice="auto",
                        max_tokens=4096,
                    )
                except Exception as llm_exc:
                    err_str = str(llm_exc)
                    print(f"\nERROR: LLM call failed — {llm_exc}")
                    if "429" in err_str and "TPD" in err_str:
                        print("You have hit Groq's free tier daily token limit (100,000 tokens/day).")
                        print("Please wait until tomorrow or upgrade at https://console.groq.com/settings/billing")
                    elif "413" in err_str or ("rate_limit_exceeded" in err_str and "TPM" in err_str):
                        print("The request exceeded the model's per-minute token limit.")
                        print("Try asking a more specific question, or request fewer rows.")
                    elif "rate_limit_exceeded" in err_str:
                        print("Groq rate limit reached. Please wait a moment and try again.")
                    else:
                        print("This usually means the model generated a malformed tool call.")
                        print("Try rephrasing your question or running again.")
                    return

                message = response.choices[0].message
                finish_reason = response.choices[0].finish_reason

                # Append assistant message to history.
                # Important: omit the tool_calls key entirely when there are none —
                # the groq 1.x SDK rejects a message dict with tool_calls=None.
                assistant_msg: dict = {
                    "role": "assistant",
                    "content": message.content or "",
                }
                if message.tool_calls:
                    assistant_msg["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in message.tool_calls
                    ]
                messages.append(assistant_msg)

                # If no tool calls, we have a final answer
                if finish_reason == "stop" or not message.tool_calls:
                    print("\n" + "─" * 60)
                    print("FINAL ANSWER:")
                    print("─" * 60)
                    print(message.content)
                    return

                # Execute each tool call via the MCP session
                for tool_call in message.tool_calls:
                    tool_name = tool_call.function.name
                    raw_args = tool_call.function.arguments
                    args = _parse_tool_arguments(raw_args, tool_name)

                    print(f"  → Tool call: {tool_name}({json.dumps(args, indent=2)})")

                    if tool_name not in tool_map:
                        tool_result_content = json.dumps(
                            {"error": f"Unknown tool '{tool_name}'."}
                        )
                    else:
                        try:
                            mcp_result = await session.call_tool(tool_name, args)
                            # mcp_result.content is a list of content blocks
                            if mcp_result.content:
                                tool_result_content = _truncate_tool_result(
                                    mcp_result.content[0].text
                                )
                            else:
                                tool_result_content = json.dumps({"result": "empty"})
                        except Exception as exc:
                            tool_result_content = json.dumps({"error": str(exc)})

                    print(f"  ← Result preview: {tool_result_content[:300]}...")

                    # Feed tool result back to the conversation
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": tool_result_content,
                        }
                    )

            print("\nWARNING: Reached maximum iterations without a final answer.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    if "--debug" in sys.argv:
        os.environ["DEBUG"] = "1"
        sys.argv.remove("--debug")

    if len(sys.argv) > 1:
        question = " ".join(sys.argv[1:])
    else:
        print("World Bank Document Research Assistant")
        print("Enter your question (or Ctrl+C to exit):")
        question = input("> ").strip()
        if not question:
            print("No question provided. Exiting.")
            sys.exit(0)

    asyncio.run(run_agent(question))


if __name__ == "__main__":
    main()