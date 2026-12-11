"""Day 3 - agent tools: document search, web search (optional), calculator."""
import ast
import logging
import math
import operator
import threading

import httpx
from langchain_core.tools import tool
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.db import SessionLocal
from app.retrieval import hybrid_search

log = logging.getLogger("tools")

TAVILY_URL = "https://api.tavily.com/search"


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    tavily_api_key: str = ""  # optional: no key = web search tool is switched off
    agent_recursion_limit: int = 12  # about 5 tool rounds + the final answer
    agent_timeout_s: float = 90.0
    llm_timeout_s: float = 25.0
    web_timeout_s: float = 10.0


agent_settings = AgentSettings()


# ---------- shared source list (so [1], [2] numbering stays consistent across tools) ----------
class SourceCollector:
    def __init__(self) -> None:
        self.items: list[dict] = []
        self._keys: dict[tuple, int] = {}
        self._lock = threading.Lock()

    def add(self, key: tuple, **data) -> int:
        with self._lock:
            if key in self._keys:
                return self._keys[key]
            ref = len(self.items) + 1
            self.items.append({"ref": ref, "cited": False, **data})
            self._keys[key] = ref
            return ref


# ---------- safe calculator (no eval) ----------
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "log": math.log,
    "log10": math.log10,
}
_CONSTS = {"pi": math.pi, "e": math.e}
_MAX_VALUE = 1e100


def _check(value):
    if isinstance(value, (int, float)) and abs(value) > _MAX_VALUE:
        raise ValueError("Number too large")
    return value


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return _check(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("Exponent too large")
        return _check(_BIN_OPS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _check(_UNARY_OPS[type(node.op)](_eval(node.operand)))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and not node.keywords
    ):
        return _check(_FUNCS[node.func.id](*[_eval(arg) for arg in node.args]))
    raise ValueError("Unsupported expression")


def safe_calculate(expression: str) -> str:
    expression = (expression or "").strip()
    if not expression or len(expression) > 200:
        return "Error: expression is empty or too long."
    try:
        result = _eval(ast.parse(expression, mode="eval"))
    except ZeroDivisionError:
        return "Error: division by zero."
    except (ValueError, TypeError, OverflowError, SyntaxError, RecursionError) as exc:
        return f"Error: could not evaluate ({exc})."
    if isinstance(result, float):
        result = round(result, 10)
    return str(result)


# ---------- web search (Tavily) ----------
def _web_results(query: str) -> list[dict]:
    last_error: Exception | None = None
    for _ in range(2):  # one retry
        try:
            response = httpx.post(
                TAVILY_URL,
                json={"query": query, "max_results": 4, "search_depth": "basic"},
                headers={"Authorization": f"Bearer {agent_settings.tavily_api_key}"},
                timeout=agent_settings.web_timeout_s,
            )
            response.raise_for_status()
            return response.json().get("results", [])
        except httpx.HTTPError as exc:
            last_error = exc
    raise last_error  # type: ignore[misc]


# ---------- guard against leaking private text through web search ----------
def _quotes_private_text(query: str, collector: SourceCollector) -> bool:
    """True when a web query repeats a long stretch of text from the user's private documents
    (a poisoned document could try to make the model send its contents to the search engine)."""
    haystack = " ".join(query.lower().split())
    if len(haystack) < 40:
        return False
    for item in list(collector.items):
        if item.get("type") != "document":
            continue
        content = " ".join(str(item.get("content", "")).lower().split())
        for start in range(0, max(1, len(content) - 39), 8):
            if content[start : start + 40] in haystack:
                return True
    return False


# ---------- tool factory (tools are bound to ONE workspace, so isolation is enforced here) ----------
def build_tools(
    workspace_id: str, document_ids: list[str] | None, collector: SourceCollector
) -> list:
    @tool
    def search_documents(query: str) -> str:
        """Search the workspace's uploaded documents. Use this first for any question about their files.
        Pass a short, specific search query. Returns numbered passages with file name and page."""
        try:
            with SessionLocal() as db:
                chunks = hybrid_search(db, workspace_id, query[:500], 5, document_ids)
        except Exception:  # noqa: BLE001 - tool errors must not crash the agent
            log.exception("search_documents failed")
            return "Error: document search is temporarily unavailable."
        if not chunks:
            return "No relevant passages found in the workspace's documents."
        lines = []
        for chunk in chunks:
            ref = collector.add(
                ("doc", chunk["chunk_id"]),
                type="document",
                document_id=chunk["document_id"],
                workspace_id=workspace_id,
                filename=chunk["filename"],
                page=chunk["page"],
                content=chunk["content"],
                title=None,
                url=None,
                score=chunk["score"],
            )
            lines.append(f"[{ref}] ({chunk['filename']}, page {chunk['page']})\n{chunk['content']}")
        return "\n\n".join(lines)

    @tool
    def calculator(expression: str) -> str:
        """Evaluate a math expression exactly, e.g. '(1200 * 0.18) + 45'. Use for any arithmetic.
        Supports + - * / // % ** parentheses, sqrt, abs, round, min, max, log, log10, pi, e."""
        return safe_calculate(expression)

    tools = [search_documents, calculator]

    if agent_settings.tavily_api_key:

        @tool
        def web_search(query: str) -> str:
            """Search the public web for current information that is not in the user's documents.
            Pass a short search query. Returns numbered results with title, URL and a snippet."""
            if _quotes_private_text(query, collector):
                log.warning("Blocked a web search that copied text from a private document")
                return (
                    "Blocked: the search query contains text copied from the user's private documents. "
                    "Search again using only short, general keywords."
                )
            try:
                results = _web_results(query[:300])
            except Exception:  # noqa: BLE001
                log.exception("web_search failed")
                return "Error: web search is temporarily unavailable."
            lines = []
            for result in results:
                url = str(result.get("url", ""))
                if not url.startswith(("http://", "https://")):
                    continue
                title = str(result.get("title") or url)[:200]
                snippet = str(result.get("content") or "")[:700]
                ref = collector.add(
                    ("web", url),
                    type="web",
                    document_id=None,
                    filename=None,
                    page=None,
                    content=snippet,
                    title=title,
                    url=url,
                    score=result.get("score"),
                )
                lines.append(f"[{ref}] {title} ({url})\n{snippet}")
            return "\n\n".join(lines) if lines else "No web results found."

        tools.append(web_search)

    return tools