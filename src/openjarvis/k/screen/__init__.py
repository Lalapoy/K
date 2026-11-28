"""K's screen: a small local web page to talk to K and see her answers.

Other parts of K call :func:`emit` (cheap, never raises) to tell the screen
what is happening. Events are appended to ``~/.openjarvis/k/screen/events.jsonl``
and the screen server streams them to the browser.
"""

from openjarvis.k.screen.events import emit, state_event

__all__ = ["emit", "state_event"]
