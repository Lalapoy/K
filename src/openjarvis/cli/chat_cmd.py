"""``jarvis chat`` — interactive multi-turn chat REPL."""

from __future__ import annotations

import logging
import sys
from typing import List, Optional

import click
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from openjarvis.cli._runtime_panel import runtime_cli_options
from openjarvis.cli._tool_names import resolve_tool_names
from openjarvis.cli._voice_chat import (
    VOICE_EXIT,
    VoiceSession,
    read_voice_input,
    read_wake_input,
    speak,
)
from openjarvis.core.config import load_config
from openjarvis.core.events import EventBus
from openjarvis.core.types import Message, Role
from openjarvis.memory import publish_completed_exchange

logger = logging.getLogger(__name__)


def _safe_rich_label(value: object) -> str:
    """Strip terminal controls and escape Rich markup in dynamic labels."""
    from openjarvis.cli._model_switch import sanitize_model_id

    return escape(sanitize_model_id(str(value)))


def _load_mcp_tools(
    config, tool_names: List[str], existing: list, console: Console
) -> tuple[list, list]:
    """Load external MCP tools for chat the same way ``ask``/``serve`` do.

    Returns ``(new_tools, clients)``; callers must keep ``clients`` alive for
    the session and close them on exit.  Never fatal: chat keeps working with
    its built-in tools when an MCP server is unreachable.
    """
    try:
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        mcp_tools, mcp_clients = load_mcp_tools_from_config(
            config.tools.mcp,
            allowed_names=set(tool_names) if tool_names else None,
            config_dir=config._config_dir,
        )
    except Exception as exc:
        console.print(f"[yellow]MCP tools unavailable: {escape(str(exc))}[/yellow]")
        return [], []

    # A built-in tool always wins over an MCP tool with the same name.
    names = {tool.spec.name for tool in existing}
    new_tools = []
    for tool in mcp_tools:
        if tool.spec.name not in names:
            names.add(tool.spec.name)
            new_tools.append(tool)
    return new_tools, mcp_clients


def _close_mcp_clients(clients: list) -> None:
    for client in clients:
        try:
            client.close()
        except Exception as exc:  # best-effort cleanup on exit
            logger.debug("Failed to close MCP client: %s", exc)


def _read_input(prompt: str = "You> ") -> Optional[str]:
    """Read user input with graceful EOF handling."""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


@click.command()
@click.option("-e", "--engine", "engine_key", default=None, help="Engine backend.")
@click.option(
    "-m",
    "--model",
    "model_name",
    default=None,
    help=(
        "Model id. Omit or use ``smart`` for preset: [intelligence] model_chat / "
        "model_short / model_long / model_code, then default_model."
    ),
)
@click.option(
    "--pick-model",
    "pick_model",
    is_flag=True,
    default=False,
    help=(
        "Show the model list before chat. Bare ``jarvis`` already does this on a TTY "
        "unless JARVIS_SKIP_MODEL_PICK=1."
    ),
)
@click.option("-a", "--agent", "agent_name", default=None, help="Agent type.")
@click.option("--tools", default=None, help="Comma-separated tool names.")
@click.option("--system", "system_prompt", default=None, help="Custom system prompt.")
@click.option(
    "--persona",
    "persona_name",
    default=None,
    help=(
        "Named persona dir under ~/.openjarvis/personas/<name>/ "
        "(overrides config). Pass 'none' to disable all persona files."
    ),
)
@click.option(
    "--voice",
    "voice_mode",
    is_flag=True,
    default=False,
    help="Enable voice I/O: mic input with silence detection + TTS response playback.",
)
@click.option(
    "--wake",
    "wake_mode",
    is_flag=True,
    default=False,
    help=(
        "Hands-free voice: listen for the wake word ([speech] wake_word, "
        "default 'Hey K') instead of pressing Enter. Implies --voice."
    ),
)
@runtime_cli_options
def chat(
    engine_key: str | None,
    model_name: str | None,
    pick_model: bool,
    agent_name: str | None,
    tools: str | None,
    system_prompt: str | None,
    persona_name: str | None,
    voice_mode: bool,
    wake_mode: bool,
    num_ctx: int | None,
    num_gpu: int | None,
    skip_runtime_panel: bool,
) -> None:
    """Start an interactive multi-turn chat session.

    Model: omit ``-m`` to use ``[intelligence] model_chat`` if set, else
    ``default_model``; ``-m smart`` is the same. Use ``--pick-model`` to open the
    engine list first (bare ``jarvis`` does this on a TTY unless
    ``JARVIS_SKIP_MODEL_PICK=1``).

    Commands during chat:
      /quit, /exit  — end session
      /clear        — clear conversation history
      /model        — show current model
      /runtime      — Ollama context + GPU offload for this session
      /help         — show available commands
      /history      — show conversation history

    Pass --voice to use microphone input (silence-detection) and hear responses
    read back via text-to-speech (kokoro local or OpenAI TTS).
    """
    console = Console(stderr=True)
    voice_mode = voice_mode or wake_mode

    config = load_config()
    bus = EventBus(record_history=False)

    import dataclasses as _dc

    effective_mf = (
        _dc.replace(config.memory_files, persona_name=persona_name)
        if persona_name is not None
        else config.memory_files
    )

    # Resolve engine
    from openjarvis.engine import get_engine
    from openjarvis.intelligence import register_builtin_models

    register_builtin_models()

    claude_only = getattr(config.k, "claude_brain", "hybrid") == "all" and getattr(
        config.k, "claude", False
    )
    resolved = None if claude_only else get_engine(config, engine_key)
    if claude_only:
        # K's brain is Claude: no local model needed (Ollama can stay off).
        from openjarvis.k.handoff import NoLocalEngine

        resolved = ("none", NoLocalEngine())
        agent_name = "none"
        model_name = "claude"
    if resolved is None:
        console.print("[red]No inference engine available.[/red]")
        sys.exit(1)

    engine_name, engine = resolved
    from openjarvis.cli._model_switch import (
        interactive_pick_model,
        resolve_chat_cli_model,
        tty_wants_model_picker,
    )

    model = ""
    if tty_wants_model_picker(pick_model):
        console.print(
            "[dim]Pick a model below, or press Enter for config default "
            "(intelligence presets / default_model).[/dim]\n",
        )
        picked = interactive_pick_model(console, engine)
        if picked:
            model = picked
    if not model:
        model = resolve_chat_cli_model(
            console=console,
            config=config,
            engine=engine,
            engine_name=engine_name,
            cli_model=model_name,
            chat_variant="chat",
        )
    if not model:
        console.print("[red]No model available.[/red]")
        sys.exit(1)

    from openjarvis.cli._runtime_panel import (
        ChatRuntimeOptions,
        interactive_pick_runtime_options,
        tty_wants_runtime_panel,
    )

    if engine_name != "ollama" and (num_ctx is not None or num_gpu is not None):
        raise click.UsageError(
            "--num-ctx and --num-gpu are supported only with --engine ollama"
        )
    if engine_name == "ollama" and tty_wants_runtime_panel(skip_runtime_panel):
        runtime_opts = interactive_pick_runtime_options(
            console,
            engine_name=engine_name,
            cli_num_ctx=num_ctx,
            cli_num_gpu=num_gpu,
        )
    elif engine_name == "ollama" and (num_ctx is not None or num_gpu is not None):
        runtime_opts = ChatRuntimeOptions(num_ctx=num_ctx, num_gpu=num_gpu)
    else:
        runtime_opts = ChatRuntimeOptions()
    engine_kwargs = runtime_opts.to_engine_kwargs(engine_name=engine_name)

    # Interactive chat is a first-class tool execution path. Apply the same
    # configured engine guardrails, RBAC, rate limiting, and audit bus as ask,
    # serve, and the SDK before constructing any agent.
    from openjarvis.security import setup_security

    security = setup_security(config, engine, bus)
    engine = security.engine

    # Resolve agent (optional)
    agent = None
    mcp_clients: list = []
    context = click.get_current_context()
    context.call_on_close(lambda: _close_mcp_clients(mcp_clients))
    agent_key = agent_name or config.agent.default_agent
    if agent_key and agent_key != "none":
        try:
            import openjarvis.agents  # noqa: F401 — trigger registration
            from openjarvis.core.registry import AgentRegistry

            if AgentRegistry.contains(agent_key):
                agent_cls = AgentRegistry.get(agent_key)
                kwargs: dict = {"bus": bus}

                if getattr(agent_cls, "accepts_tools", False):
                    tool_names_list = resolve_tool_names(
                        tools,
                        getattr(config.tools, "enabled", None),
                        getattr(config.agent, "tools", None),
                    )
                    tool_instances = []
                    if tool_names_list:
                        import openjarvis.tools  # noqa: F401 — trigger registration
                        from openjarvis.core.registry import ToolRegistry
                        from openjarvis.tools._stubs import BaseTool

                        for tname in tool_names_list:
                            if ToolRegistry.contains(tname):
                                tcls = ToolRegistry.get(tname)
                                if isinstance(tcls, type) and issubclass(
                                    tcls, BaseTool
                                ):
                                    from openjarvis.tools._paths import file_tool_kwargs

                                    tool_instances.append(
                                        tcls(**file_tool_kwargs(tname, config))
                                    )
                                elif isinstance(tcls, BaseTool):
                                    tool_instances.append(tcls)
                    mcp_tools, mcp_clients = _load_mcp_tools(
                        config, tool_names_list, tool_instances, console
                    )
                    tool_instances.extend(mcp_tools)
                    if tool_instances:
                        kwargs["tools"] = tool_instances
                    kwargs["max_turns"] = config.agent.max_turns

                    def _confirm(prompt: str) -> bool:
                        console.print(
                            f"[yellow]Confirm:[/yellow] {prompt} [y/N] ",
                            end="",
                        )
                        ans = input().strip().lower()
                        return ans in ("y", "yes")

                    kwargs["interactive"] = True
                    kwargs["confirm_callback"] = _confirm

                from openjarvis.security.runtime import agent_security_kwargs

                kwargs.update(
                    agent_security_kwargs(
                        agent_cls,
                        capability_policy=security.capability_policy,
                        rate_limiter=security.rate_limiter,
                        agent_id=agent_key,
                    )
                )

                import inspect as _inspect

                if (
                    "prompt_builder"
                    in _inspect.signature(agent_cls.__init__).parameters
                ):
                    from openjarvis.prompt.builder import SystemPromptBuilder

                    kwargs["prompt_builder"] = SystemPromptBuilder(
                        agent_template=config.agent.default_system_prompt or "",
                        memory_files_config=effective_mf,
                        system_prompt_config=config.system_prompt,
                    )

                agent = agent_cls(engine, model, **kwargs)
                from openjarvis.security.runtime import wire_agent_security

                wire_agent_security(
                    agent,
                    bus=bus,
                    capability_policy=security.capability_policy,
                    rate_limiter=security.rate_limiter,
                    agent_id=agent_key,
                )
                if agent is not None and engine_kwargs:
                    # Agents like NativeReActAgent do not accept engine_options
                    # in __init__; session opts live on BaseAgent._engine_options.
                    setattr(agent, "_engine_options", dict(engine_kwargs))
        except Exception as exc:
            console.print(
                f"[yellow]Agent '{_safe_rich_label(agent_key)}' failed: "
                f"{escape(str(exc))}[/yellow]"
            )
            # Chat falls back to the bare engine; don't keep MCP servers open.
            _close_mcp_clients(mcp_clients)
            mcp_clients = []

    # Keep voice state outside the core chat path so picker/runtime changes can
    # be layered independently. Loaded speech models live for this session.
    voice_session = VoiceSession(config) if voice_mode else None
    if voice_session is not None and sys.stdin.isatty():
        # Overlap model loading with the user's first utterance instead of
        # paying for it inside the first turn.
        voice_session.warm_up()

    # Print banner
    if wake_mode:
        wake_phrase = (config.speech.wake_word or "Hey K").split(",")[0].strip()
        voice_hint = (
            f"  [magenta]Hands-free ON[/magenta] — say "
            f"“{escape(wake_phrase)}” then your request; Ctrl-C to quit.\n"
        )
    elif voice_mode:
        voice_hint = (
            "  [magenta]Voice mode ON[/magenta] — type normally, or press Enter "
            "to speak; silence stops recording.\n"
        )
    else:
        voice_hint = ""
    console.print(
        f"[green bold]OpenJarvis Chat[/green bold]\n"
        f"  Engine: [cyan]{_safe_rich_label(engine_name)}[/cyan]  "
        f"Model: [cyan]{_safe_rich_label(model)}[/cyan]"
        f"  Agent: [cyan]{_safe_rich_label(agent_key or 'direct')}[/cyan]\n"
        f"  Runtime: [cyan]{runtime_opts.summary(engine_name=engine_name)}[/cyan]\n"
        f"{voice_hint}"
        f"  Type /help for commands, /quit to exit.\n",
    )

    # Background-work status banner (disappears after first user message)
    from openjarvis.cli._bg_state import get_status
    from openjarvis.cli._chat_banner import render_startup_banner

    _banner = render_startup_banner(get_status())
    if _banner:
        console.print(f"[dim cyan]{_banner}[/dim cyan]")

    # K tells Owen what changed since the last run, or what broke.
    if wake_mode and getattr(config.k, "self_report", False):
        try:
            from openjarvis.k.report import startup_report

            _report = startup_report()
            if _report:
                assert voice_session is not None
                console.print(Markdown(_report))
                speak(_report, console, voice_session)
        except Exception:
            logger.debug("K startup report failed", exc_info=True)

    # Completion-notification dispatcher (fires once per task per session)
    from openjarvis.cli._chat_notifications import NotificationDispatcher

    _notifications = NotificationDispatcher(get_status())

    # Automatic long-term memory — extracts durable facts in the background.
    memory_service = None
    try:
        from openjarvis.memory import build_memory_service

        memory_service = build_memory_service(config, engine, model, event_bus=bus)
        if memory_service is not None:
            context.call_on_close(memory_service.stop)
            memory_service.start()
            console.print("[dim]  Memory: active[/dim]")
    except Exception as exc:
        console.print(f"[yellow]Memory service unavailable: {exc}[/yellow]")
        memory_service = None

    # The document backend and automatic fact store are separate persistence
    # mechanisms. Context injection combines both at read time so facts from
    # previous sessions are immediately available without a manual index step.
    memory_backend = None
    if config.agent.context_from_memory:
        from openjarvis.cli.ask import _get_memory_backend

        memory_backend = _get_memory_backend(config)

    # Conversation state
    if not system_prompt:
        from openjarvis.prompt.builder import SystemPromptBuilder

        builder = SystemPromptBuilder(
            agent_template=config.agent.default_system_prompt or "",
            memory_files_config=effective_mf,
            system_prompt_config=config.system_prompt,
        )
        system_prompt = builder.build()

    history: List[Message] = []
    if system_prompt:
        history.append(Message(role=Role.SYSTEM, content=system_prompt))

    # REPL loop
    while True:
        for note in _notifications.diff(get_status()):
            console.print(f"[dim cyan]{note}[/dim cyan]")

        if voice_mode:
            assert voice_session is not None
            reader = read_wake_input if wake_mode else read_voice_input
            result = reader(console, voice_session)
            if result is VOICE_EXIT:
                console.print("\n[dim]Goodbye![/dim]")
                break
            if result is None:
                continue  # nothing heard, loop again
            user_input = result
        else:
            user_input = _read_input()
            if user_input is None:
                console.print("\n[dim]Goodbye![/dim]")
                break
            user_input = user_input.strip()
            if not user_input:
                continue

        # Handle slash commands
        cmd = user_input.lower()
        if cmd in ("/quit", "/exit", "/q"):
            console.print("[dim]Goodbye![/dim]")
            break
        elif cmd == "/clear":
            history = []
            if system_prompt:
                history.append(Message(role=Role.SYSTEM, content=system_prompt))
            console.print("[dim]History cleared.[/dim]")
            continue
        elif cmd == "/model":
            console.print(
                f"Model: [cyan]{_safe_rich_label(model)}[/cyan]  "
                f"Engine: [cyan]{_safe_rich_label(engine_name)}[/cyan]"
            )
            continue
        elif cmd == "/runtime":
            console.print(
                f"Runtime: [cyan]{runtime_opts.summary(engine_name=engine_name)}[/cyan]"
            )
            if engine_kwargs:
                console.print(f"  engine kwargs: {engine_kwargs}")
            continue
        elif cmd == "/help":
            console.print(
                "[bold]Commands:[/bold]\n"
                "  /quit, /exit  — end session\n"
                "  /clear        — clear conversation\n"
                "  /model        — show model info\n"
                "  /runtime      — Ollama context + GPU offload for this session\n"
                "  /history      — show conversation\n"
                "  /help         — this message"
            )
            continue
        elif cmd == "/history":
            if not history:
                console.print("[dim]No history yet.[/dim]")
            else:
                for msg in history:
                    role_str = msg.role if isinstance(msg.role, str) else msg.role.value
                    role = role_str.upper()
                    console.print(f"[bold]{role}:[/bold] {msg.content[:200]}")
            continue

        # K: read/send e-mail and WhatsApp. Sending needs a spoken yes.
        if getattr(config.k, "messaging", False):
            try:
                from openjarvis.k.messaging import handle as handle_messaging

                msg_reply = handle_messaging(user_input)
            except Exception:
                logger.debug("K messaging failed", exc_info=True)
                msg_reply = None
            if msg_reply is not None:
                console.print(Markdown(msg_reply.text))
                if voice_mode:
                    assert voice_session is not None
                    speak(msg_reply.text, console, voice_session)
                    voice_session.awaiting_follow_up = wake_mode and msg_reply.follow_up
                continue

        if wake_mode:
            from openjarvis.k.quick import quick_answer

            instant = quick_answer(user_input)
            if instant is not None:
                # Clock questions don't need the model; skip seconds of
                # inference on a small machine.
                assert voice_session is not None
                console.print(Markdown(instant))
                speak(instant, console, voice_session)
                voice_session.awaiting_follow_up = True
                continue

        # K: live lookups (nearby places, web search) for obvious requests,
        # because a small local model can't be relied on to call tools.
        thinking_ack = None
        model_input = user_input
        lookup_result = None
        if getattr(config.k, "lookups", False):
            from openjarvis.k.lookup import parse_places, parse_web

            if parse_web(user_input) or parse_places(user_input):
                from openjarvis.k.lookup import lookup

                if wake_mode:
                    from openjarvis.cli._voice_chat import acknowledge_in_background

                    assert voice_session is not None
                    thinking_ack = acknowledge_in_background(console, voice_session)
                with console.status("[dim]Looking that up...[/dim]"):
                    try:
                        lookup_result = lookup(user_input, config.k.location)
                    except Exception:
                        logger.debug("K lookup failed", exc_info=True)
        if lookup_result is not None and lookup_result.answer:
            console.print(Markdown(lookup_result.answer))
            if voice_mode:
                assert voice_session is not None
                if thinking_ack is not None:
                    thinking_ack.join(timeout=10)
                speak(lookup_result.answer, console, voice_session)
                voice_session.awaiting_follow_up = wake_mode
            continue
        if lookup_result is not None and lookup_result.context:
            model_input = f"{user_input}\n\n{lookup_result.context}"

        # K: hard questions go to Claude (Claude Code on this Mac). Returns
        # None for the local model, or when Claude can't be reached.
        claude_reply = None
        claude_problem = ""
        k_route = None
        if getattr(config.k, "claude", False):
            from openjarvis.k import screen as k_screen
            from openjarvis.k.handoff import route_and_ask

            k_screen.emit("user", text=user_input, source="voice" if voice_mode else "terminal")
            k_screen.state_event("thinking")

            k_route, claude_reply, claude_problem = route_and_ask(
                user_input,
                model_input,
                history,
                config.k,
                console,
                voice_session if wake_mode else None,
                thinking_ack,
            )
            thinking_ack = None
        if claude_reply is None and claude_problem and (
            getattr(config.k, "claude_brain", "hybrid") == "all"
        ):
            # Claude-only brain: no local model to fall back on, so say so.
            from openjarvis.k.router import brain_down_line

            down = brain_down_line(claude_problem)
            k_screen.emit("answer", text=down, blocks=[])
            k_screen.state_event("idle")
            console.print(Markdown(down))
            if voice_mode:
                assert voice_session is not None
                speak(down, console, voice_session)
                voice_session.awaiting_follow_up = False
            continue
        if claude_reply is not None:
            history.append(Message(role=Role.USER, content=user_input))
            history.append(Message(role=Role.ASSISTANT, content=claude_reply.full))
            from openjarvis.k.screen.blocks import extract as _extract_blocks

            _shown, _blocks = _extract_blocks(claude_reply.full)
            k_screen.emit("answer", text=_shown, spoken=claude_reply.spoken, blocks=_blocks)
            k_screen.state_event("idle")
            console.print()
            console.print(Markdown(claude_reply.full))
            console.print()
            if voice_mode:
                assert voice_session is not None
                if not claude_reply.streamed:
                    speak(claude_reply.spoken or claude_reply.full, console, voice_session)
                voice_session.awaiting_follow_up = wake_mode
            continue

        # Add user message
        history.append(Message(role=Role.USER, content=model_input))

        generation_history = history
        agent_context_message = None
        if config.agent.context_from_memory:
            try:
                from openjarvis.memory import load_configured_facts
                from openjarvis.tools.storage.context import (
                    ContextConfig,
                    inject_context,
                )

                if memory_service is not None and hasattr(memory_service, "list_facts"):
                    facts = memory_service.list_facts()
                else:
                    facts = load_configured_facts(config)
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=config.memory.context_max_tokens,
                )
                context_messages = inject_context(
                    user_input,
                    [] if agent is not None else history,
                    memory_backend,
                    config=ctx_cfg,
                    facts=facts,
                )
                if agent is not None:
                    if context_messages:
                        agent_context_message = context_messages[0]
                else:
                    generation_history = context_messages
            except Exception:
                logger.debug("Failed to inject memory context", exc_info=True)

        # Hands-free: say a short "one moment" while the model works, so the
        # user knows they were heard. Runs alongside generation.
        if wake_mode and thinking_ack is None:
            from openjarvis.cli._voice_chat import acknowledge_in_background

            assert voice_session is not None
            thinking_ack = acknowledge_in_background(console, voice_session)

        # Generate response even when optional memory context is unavailable.
        try:
            if agent is not None:
                from openjarvis.agents._stubs import AgentContext

                agent_context = AgentContext()
                if agent_context_message is not None:
                    agent_context.conversation.add(agent_context_message)
                for msg in history[:-1]:
                    if msg.role != Role.SYSTEM:
                        agent_context.conversation.add(msg)
                response = agent.run(model_input, context=agent_context)
                content = (
                    response.content if hasattr(response, "content") else str(response)
                )
            else:
                result = engine.generate(
                    generation_history,
                    model=model,
                    **engine_kwargs,
                )
                content = (
                    result.get("content", "")
                    if isinstance(result, dict)
                    else str(result)
                )

            # K: Llama hedged on a real question, so ask Claude once.
            late_reply = None
            if (
                getattr(config.k, "claude", False)
                and k_route is not None
                and not claude_problem
                and k_route.tier == "local"
            ):
                from openjarvis.k.handoff import escalate_unsure

                late_reply = escalate_unsure(
                    user_input, content, history, config.k, console,
                    voice_session if wake_mode else None,
                )
                if late_reply is not None:
                    content = late_reply.full
            history.append(Message(role=Role.ASSISTANT, content=content))
            console.print()
            console.print(Markdown(content))
            console.print()
            if voice_mode:
                assert voice_session is not None
                spoken = content
                if late_reply is not None:
                    spoken = late_reply.spoken or content
                if claude_problem and wake_mode:
                    from openjarvis.k.router import fallback_line

                    spoken = f"{fallback_line(claude_problem)} {spoken}"
                if wake_mode:
                    from openjarvis.cli._voice_chat import spoken_summary

                    # Small local models sometimes ramble; long answers stay
                    # on screen and only the start is read out.
                    spoken = spoken_summary(content)
                if thinking_ack is not None:
                    thinking_ack.join(timeout=10)
                from openjarvis.k import screen as k_screen

                k_screen.emit("answer", text=content, spoken=spoken, blocks=[])
                speak(spoken, console, voice_session)
                voice_session.awaiting_follow_up = wake_mode

            publish_completed_exchange(
                bus,
                user_input,
                content,
                source="cli.chat",
            )
        except KeyboardInterrupt:
            console.print("\n[dim]Generation interrupted.[/dim]")
        except Exception as exc:
            console.print(f"\n[red]Error: {exc}[/red]\n")


__all__ = ["chat"]
