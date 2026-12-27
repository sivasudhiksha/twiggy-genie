"""Gemini chat orchestration with MCP-backed, server-enforced safety gates."""
import json
import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

import core

load_dotenv(Path(__file__).with_name(".env"), override=False)
logger = logging.getLogger(__name__)

DEFAULT_STATE = {
    "turn": 0,
    "pending_preview_id": None,
    "preview_turn": None,
    "preview_ready": False,
    "awaiting_high_value": False,
    "high_value_approved_turn": None,
    "high_value_digest": None,
    "high_value_total": None,
}
ALIASES = {
    "peanut": ("peanut", "groundnut", "nut", "nuts"),
    "tree_nut": ("tree nut", "nut", "nuts", "almond", "cashew", "walnut", "pecan", "pistachio", "hazelnut"),
    "dairy": ("dairy", "milk", "lactose", "butter", "cheese"),
    "egg": ("egg",),
    "gluten": ("gluten", "wheat"),
    "shellfish": ("shellfish", "shrimp", "prawn", "crab", "lobster", "prawns"),
    "soy": ("soy", "soya"),
}

core.db.execute("""
CREATE TABLE IF NOT EXISTS genie_sessions(
    user_id INT NOT NULL,
    conversation_id TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY(user_id, conversation_id)
)
""")


def explicit_yes(message):
    return bool(re.fullmatch(
        r"\s*yes(?:\s*,?\s*please)?\s*[.!]?\s*",
        message,
        re.IGNORECASE,
    ))


def explicit_no(message):
    return bool(re.fullmatch(r"\s*no(?:\s*,?\s*thanks)?\s*[.!]?\s*", message, re.IGNORECASE))


def chat_restrictions(message):
    normalized = re.sub(r"[^a-z0-9]+", " ", message.lower()).strip()
    words = f" {normalized} "
    labels = {a.lower().replace(" ", "_") for d in core.D.values() for a in d["allergens"]}
    allergens = set()
    for label in labels:
        aliases = ALIASES.get(label, (label.replace("_", " "),))
        variants = {variant for alias in aliases for variant in (alias, alias + "s")}
        if any(f" {alias} " in words for alias in variants):
            allergens.add(label)

    diet = None
    if re.search(r"\bjain\b", normalized):
        diet = "jain"
    elif re.search(r"\bvegan\b", normalized):
        diet = "veg"
        if "dairy" in labels:
            allergens.add("dairy")
    elif re.search(r"\bvegetarian\b|\bveg\b", normalized):
        diet = "veg"
    elif re.search(r"\beggetarian\b", normalized):
        diet = "eggetarian"
    return allergens, diet


def require_safe_dish(profile, dish_id):
    dish = core.D.get(dish_id)
    if not dish:
        raise ValueError("unknown dish")
    reason = core.violation(profile, dish)
    if reason:
        raise ValueError("BLOCKED: " + reason)


def require_prior_order_approval(state, turn, confirmation_id, approved_id):
    if (not approved_id or approved_id != confirmation_id
            or state.get("pending_preview_id") != confirmation_id
            or not state.get("preview_ready")
            or state.get("preview_turn") is None
            or state["preview_turn"] >= turn):
        raise ValueError("Show a cart preview and wait for the user's yes in a later message.")


def require_high_value_approval(state, turn, confirm_high_value, total, digest):
    if confirm_high_value and (
        total <= 2000
        or state.get("high_value_approved_turn") != turn
        or state.get("high_value_total") != total
        or state.get("high_value_digest") != digest
    ):
        raise ValueError("Ask the user to confirm the above-Rs-2,000 amount in a later message first.")


def _load_state(uid, conversation_id):
    row = core.db.execute(
        "SELECT state FROM genie_sessions WHERE user_id=? AND conversation_id=?",
        (uid, conversation_id),
    ).fetchone()
    return {**DEFAULT_STATE, **(json.loads(row["state"]) if row else {})}


def _save_state(uid, conversation_id, state):
    core.db.execute(
        "INSERT OR REPLACE INTO genie_sessions VALUES(?,?,?)",
        (uid, conversation_id, json.dumps(state)),
    )


def _safe_result(value):
    if isinstance(value, dict):
        return {
            key: _safe_result(item)
            for key, item in value.items()
            if key.lower() != "description"
        }
    if isinstance(value, list):
        return [_safe_result(item) for item in value]
    return value


def _unwrap_result(result):
    value = result.structuredContent
    if isinstance(value, dict) and "result" in value:
        return value["result"]
    if value is not None:
        return value
    text = "\n".join(part.text for part in (result.content or []) if getattr(part, "text", None))
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _tool_declaration(tool):
    def clean_schema(schema):
        if isinstance(schema, dict):
            return {
                key: clean_schema(value)
                for key, value in schema.items()
                if key not in ("$schema", "additionalProperties", "title")
            }
        if isinstance(schema, list):
            return [clean_schema(value) for value in schema]
        return schema

    return {
        "name": tool.name,
        "description": tool.description or "",
        "parameters": clean_schema(tool.inputSchema),
    }


async def _model_stream(client, model, contents, config):
    response_text = []
    calls = []
    stream = await client.aio.models.generate_content_stream(
        model=model,
        contents=contents,
        config=config,
    )
    async for chunk in stream:
        for candidate in chunk.candidates or []:
            for part in (candidate.content.parts if candidate.content else []):
                if part.text:
                    response_text.append(part.text)
                    yield {"type": "text", "text": part.text}
                if part.function_call:
                    call = part.function_call
                    calls.append({"name": call.name, "args": dict(call.args or {})})
    yield {"type": "_complete", "text": "".join(response_text), "calls": calls}


def _profile_for_prompt(uid):
    profile = core.profile(uid)
    return {
        "diet": profile["diet"],
        "allergens": profile["allergens"],
        "city": profile["city"],
        "budget": profile["budget"],
    }


async def stream_chat(uid, token, body):
    """Yield SSE event dictionaries for one authenticated chat turn."""
    message = body.get("message")
    conversation_id = body.get("conversation_id")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        yield {"type": "error", "message": "Enter a message of 1 to 4,000 characters."}
        return
    if not isinstance(conversation_id, str) or not conversation_id.strip() or len(conversation_id) > 100:
        yield {"type": "error", "message": "A valid conversation id is required."}
        return

    state = _load_state(uid, conversation_id)
    state["turn"] += 1
    turn = state["turn"]
    approved_id = None
    client = None

    try:
        old_profile = core.profile(uid)
        allergens, diet = chat_restrictions(message)
        core.record_chat_safety(uid, allergens, diet)
        safety_profile = core.profile(uid)
        if (safety_profile["diet"] != old_profile["diet"]
                or safety_profile["allergens"] != old_profile["allergens"]):
            state.update(
                pending_preview_id=None,
                preview_turn=None,
                preview_ready=False,
                awaiting_high_value=False,
                high_value_approved_turn=None,
                high_value_digest=None,
                high_value_total=None,
            )
        removed = []
        for item in core.cart(uid)["items"]:
            dish = core.D[item["dish_id"]]
            if core.violation(safety_profile, dish):
                core.add(uid, item["dish_id"], 0)
                removed.append(item["name"])
        safety_notice = (
            {"type": "safety_notice", "message": "Removed newly restricted cart items: " + ", ".join(removed)}
            if removed else None
        )
        if explicit_no(message):
            state.update(
                pending_preview_id=None,
                preview_turn=None,
                preview_ready=False,
                awaiting_high_value=False,
                high_value_approved_turn=None,
                high_value_digest=None,
                high_value_total=None,
            )
        else:
            state["high_value_approved_turn"] = None
            if state["awaiting_high_value"] and explicit_yes(message):
                try:
                    current_cart, _, current_digest = core._checked(uid)
                    if (current_cart["total"] == state.get("high_value_total")
                            and current_digest == state.get("high_value_digest")):
                        state["high_value_approved_turn"] = turn
                    else:
                        state["awaiting_high_value"] = False
                except ValueError:
                    state["awaiting_high_value"] = False
            if (state.get("preview_ready") and state.get("preview_turn") is not None
                    and state["preview_turn"] < turn and explicit_yes(message)):
                approved_id = state.get("pending_preview_id")
        _save_state(uid, conversation_id, state)
        if safety_notice:
            yield safety_notice
        yield {"type": "cart", "cart": core.cart(uid)}

        from google import genai

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            yield {"type": "error", "message": "Gemini is not configured. Set GEMINI_API_KEY in .env or the environment."}
            return
        client = genai.Client(api_key=api_key)
        model = os.getenv("GEMINI_MODEL", "gemini-4-neon")
        mcp_url = os.getenv("MCP_CLIENT_URL", f"http://127.0.0.1:{os.getenv('PORT', '8000')}/mcp")

        history = body.get("history", [])
        contents = []
        if isinstance(history, list):
            for item in history[-20:]:
                if (isinstance(item, dict) and item.get("role") in ("user", "model")
                        and isinstance(item.get("text"), str)):
                    contents.append({"role": item["role"], "parts": [{"text": item["text"][:4000]}]})
        contents.append({"role": "user", "parts": [{"text": message.strip()}]})
        profile_info = _profile_for_prompt(uid)
        system_instruction = (
            "You are Genie, a friendly Indian food ordering assistant. Use the provided MCP tools for menu, "
            "cart and order facts. Never claim a tool succeeded if it did not. Ask one concise clarifying "
            "question when the request is unclear; do not guess. For follow-ups, use conversation and cart "
            "context: 'make it two' means set the selected dish quantity to 2 (add_to_cart qty=2), and "
            "'something less spicy' means search for a lower spice level. Respect the provided diet, "
            "allergens and budget. Never mention or rely on restaurant descriptions. After any cart change, "
            "show the full cart preview and ask the user to say yes in a later message before placing it. "
            "For totals above Rs 2,000, first show the amount and ask for an extra confirmation; after the "
            "user confirms that amount, show a fresh full preview and ask for a separate later yes to place "
            "the order. Never call place_order in the same message as a preview. "
            f"Effective user constraints: {json.dumps(profile_info, ensure_ascii=True)}"
        )

        async with streamablehttp_client(mcp_url, headers={"Authorization": f"Bearer {token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                mcp_tools = (await session.list_tools()).tools
                declarations = [_tool_declaration(tool) for tool in mcp_tools]
                config = {
                    "system_instruction": system_instruction,
                    "tools": [{"function_declarations": declarations}],
                    "automatic_function_calling": {"disable": True},
                    "temperature": 0.25,
                }
                finished = False
                for _ in range(8):
                    complete = None
                    async for event in _model_stream(client, model, contents, config):
                        if event["type"] == "_complete":
                            complete = event
                            break
                        yield event
                    if complete is None:
                        yield {"type": "error", "message": "Gemini returned no response."}
                        return
                    if not complete["calls"]:
                        finished = True
                        break

                    model_parts = []
                    for call in complete["calls"]:
                        model_parts.append({"function_call": call})
                    contents.append({"role": "model", "parts": model_parts})
                    for call in complete["calls"]:
                        name, arguments = call["name"], call["args"]
                        yield {"type": "tool_call", "name": name, "arguments": arguments}
                        try:
                            if name == "add_to_cart":
                                require_safe_dish(core.profile(uid), arguments.get("dish_id", ""))
                                state["pending_preview_id"] = None
                                state["preview_turn"] = None
                                state["preview_ready"] = False
                                state["awaiting_high_value"] = False
                                state["high_value_approved_turn"] = None
                                state["high_value_digest"] = None
                                state["high_value_total"] = None
                            elif name == "preview_order":
                                current_cart = core.cart(uid)
                                for item in current_cart["items"]:
                                    require_safe_dish(core.profile(uid), item["dish_id"])
                                confirm_high_value = arguments.get("confirm_high_value", False)
                                _, _, current_digest = core._checked(uid)
                                require_high_value_approval(
                                    state, turn, confirm_high_value, current_cart["total"], current_digest
                                )
                                if not confirm_high_value:
                                    state["high_value_approved_turn"] = None
                            elif name == "place_order":
                                require_prior_order_approval(
                                    state,
                                    turn,
                                    arguments.get("confirmation_id"),
                                    approved_id,
                                )
                                for item in core.cart(uid)["items"]:
                                    require_safe_dish(core.profile(uid), item["dish_id"])

                            result = await session.call_tool(name, arguments)
                            if result.isError:
                                value = {"error": _unwrap_result(result)}
                            else:
                                value = _safe_result(_unwrap_result(result))
                                if name == "search_restaurants" and isinstance(value, list):
                                    value = [
                                        dish for dish in value
                                        if dish.get("id") in core.D and not core.violation(core.profile(uid), core.D[dish["id"]])
                                    ]
                                elif name == "get_menu" and isinstance(value, dict):
                                    value["dishes"] = [
                                        dish for dish in value.get("dishes", [])
                                        if dish.get("id") in core.D and not core.violation(core.profile(uid), core.D[dish["id"]])
                                    ]
                            if name == "preview_order":
                                if isinstance(value, dict) and value.get("confirmation_id"):
                                    state.update(
                                        pending_preview_id=value["confirmation_id"],
                                        preview_turn=turn,
                                        preview_ready=False,
                                        awaiting_high_value=False,
                                        high_value_approved_turn=None,
                                        high_value_digest=None,
                                        high_value_total=None,
                                    )
                                elif isinstance(value, dict) and value.get("total", 0) > 2000:
                                    _, _, digest = core._checked(uid)
                                    state.update(
                                        pending_preview_id=None,
                                        preview_turn=None,
                                        preview_ready=False,
                                        awaiting_high_value=True,
                                        high_value_approved_turn=None,
                                        high_value_digest=digest,
                                        high_value_total=value["total"],
                                    )
                                elif isinstance(value, dict):
                                    state.update(
                                        awaiting_high_value=False,
                                        high_value_approved_turn=None,
                                        high_value_digest=None,
                                        high_value_total=None,
                                    )
                            if name in ("place_order", "track_order", "cancel_order") and isinstance(value, dict):
                                yield {"type": "order", "order": value}
                                if name == "place_order":
                                    state.update(
                                        pending_preview_id=None,
                                        preview_turn=None,
                                        preview_ready=False,
                                        awaiting_high_value=False,
                                        high_value_approved_turn=None,
                                        high_value_digest=None,
                                        high_value_total=None,
                                    )
                            yield {"type": "tool_result", "name": name, "result": value}
                        except (ValueError, KeyError, TypeError) as exc:
                            if name == "place_order" and approved_id and state.get("preview_ready"):
                                state.update(
                                    pending_preview_id=None,
                                    preview_turn=None,
                                    preview_ready=False,
                                )
                            value = {"error": str(exc)}
                            yield {"type": "tool_result", "name": name, "result": value}
                        yield {"type": "cart", "cart": core.cart(uid)}
                        contents.append({
                            "role": "user",
                            "parts": [{"function_response": {"name": name, "response": {"result": value}}}],
                        })
                    _save_state(uid, conversation_id, state)
                if not finished:
                    yield {"type": "error", "message": "Genie reached the tool-call limit for this turn. Please try again."}
                    return

        if state.get("pending_preview_id") and state.get("preview_turn") == turn:
            state["preview_ready"] = True
        _save_state(uid, conversation_id, state)
        yield {"type": "done"}
    except Exception as exc:
        logger.error("Genie request failed (%s)", type(exc).__name__)
        yield {"type": "error", "message": f"Genie could not complete the request ({type(exc).__name__}). Check the server configuration and try again."}
    finally:
        if client is not None:
            await client.aio.aclose()
