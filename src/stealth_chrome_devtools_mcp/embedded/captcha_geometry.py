"""Where a captcha widget is on the page, as one scan measured it (T-26615).

The plain records ``captcha_clicker`` scans into, and the geometry that says
whether a checkbox can be clicked yet; nothing here talks to Chrome.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Where the checkbox sits relative to its iframe's top-left corner, in CSS px.
#: Turnstile's widget is 300x65, reCAPTCHA's anchor frame 302x78, hCaptcha's
#: checkbox frame is laid out like reCAPTCHA's.
CHECKBOX_OFFSETS: dict[str, tuple[float, float]] = {
    "turnstile": (30, 28),
    "recaptcha-v2": (27, 30),
    "hcaptcha": (27, 28),
}


@dataclass(frozen=True)
class Step:
    """One frame of the chain from the top document down to a provider frame
    (``captcha_frames``): its id, the target (None: the tab) whose process holds the
    document its ``<iframe>`` element is in, and whether it is a target of its own."""

    frame_id: str
    owner_root: str | None
    target: bool


@dataclass(frozen=True)
class Level:
    """A wrapper of the chain that is a target of its own, as a click's hit test
    must ask it: its flattened session, where its viewport is in the top viewport
    (``x``, ``y``) and at what scale, and the ``<iframe>`` that must be on top in it."""

    session: str
    x: float
    y: float
    scale: float
    owner: int


@dataclass(frozen=True)
class CaptchaHit:
    type: str
    frame_id: str
    iframe_x: float
    iframe_y: float
    iframe_width: float
    iframe_height: float
    src: str
    already_checked: bool
    viewport_width: float | None = None
    viewport_height: float | None = None
    #: The ``<iframe>`` element, which a hit test at the checkbox must answer: the
    #: widget's own, or the first wrapper of its chain that is a target of its own.
    owner_node_id: int | None = None
    #: The page's scroll (``cssVisualViewport.pageX/Y``): viewport + scroll is
    #: the document point ``DOM.getNodeForLocation`` takes.
    scroll_x: float = 0.0
    scroll_y: float = 0.0
    #: A CSS ``transform: scale()`` on the widget: its box on screen over its
    #: layout width. The checkbox offsets are in the widget's own pixels.
    scale: float = 1.0
    #: The wrappers below the first target of the chain, top-down (``Level``): each one
    #: a click's hit test is asked again in; empty for a widget a hit test of the top
    #: document alone answers.
    levels: tuple[Level, ...] = ()
    #: The chain of frames the box was measured through (``Step``): what the press
    #: measures again to know that no wrapper has moved since (``captcha_frames``).
    steps: tuple[Step, ...] = ()
    #: What every wrapper above the widget shows of it, in the top viewport
    #: (left, top, right, bottom); None for a widget with no wrapper.
    clip: tuple[float, float, float, float] | None = None
    #: A box found IN the page (``captcha_checkbox``), not a provider's iframe: what
    #: it is called (the checkbox's accessible name, or the rule's note) and the id
    #: the page-side registry knows its element by. ``iframe_*`` hold its own box.
    label: str = ""
    target: str = ""
    #: The page's origin (``location.origin``) when the box was found: what an unsafe
    #: press bans (``captcha_checkbox.disown``), since a page chooses the rest.
    origin: str = ""

    def checkbox_point(self) -> tuple[float, float]:
        if self.type not in CHECKBOX_OFFSETS:  # a box found in the page: its middle
            return (
                self.iframe_x + self.iframe_width / 2,
                self.iframe_y + self.iframe_height / 2,
            )
        offset_x, offset_y = CHECKBOX_OFFSETS[self.type]
        return (
            self.iframe_x + offset_x * self.scale,
            self.iframe_y + offset_y * self.scale,
        )

    def on_screen(self) -> bool:
        """Whether the checkbox is inside the viewport: a mouse event outside it
        reaches nothing, so such a widget is left until the page scrolls to it."""
        if self.iframe_width <= 0 or self.iframe_height <= 0:
            return False
        x, y = self.checkbox_point()
        if x < 0 or y < 0:
            return False
        if self.viewport_width is not None and x > self.viewport_width:
            return False
        if self.clip is not None:
            left, top, right, bottom = self.clip
            if not (left <= x <= right and top <= y <= bottom):
                return False
        return self.viewport_height is None or y <= self.viewport_height

    def visible(self) -> bool:
        """Whether any of the frame is on screen (how a shown puzzle is told
        from the parked one each provider keeps at ``top: -10000px``)."""
        if self.iframe_width <= 1 or self.iframe_height <= 1:
            return False
        if (
            self.iframe_x + self.iframe_width <= 0
            or self.iframe_y + self.iframe_height <= 0
        ):
            return False
        if self.clip is not None:
            left, top, right, bottom = self.clip
            if (
                self.iframe_x + self.iframe_width <= left
                or self.iframe_x >= right
                or self.iframe_y + self.iframe_height <= top
                or self.iframe_y >= bottom
            ):
                return False
        if self.viewport_width is not None and self.iframe_x >= self.viewport_width:
            return False
        return self.viewport_height is None or self.iframe_y < self.viewport_height


@dataclass
class ScanResult:
    """What one scan of a tab saw: the checkboxes, and whether a puzzle is up."""

    hits: list[CaptchaHit] = field(default_factory=list)
    challenge_showing: bool = False
    #: Provider frames listed but not measurable this time (hidden, detached):
    #: still there, so the monitor keeps what it knows of them.
    unmeasured: list[str] = field(default_factory=list)
    #: A provider frame was listed by ``Target.getTargets``, so it is out of process.
    out_of_process: bool = False
    #: ``(kind, frame_id, url)`` of every provider frame the scan looked at.
    frames: list[tuple[str, str, str]] = field(default_factory=list)
    #: Each of them: the chain of frames from the top document down to it.
    paths: dict[str, tuple[Step, ...]] = field(default_factory=dict)

    def clickable(self) -> list[CaptchaHit]:
        return [hit for hit in self.hits if not hit.already_checked and hit.on_screen()]
