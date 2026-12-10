"""The CDP events a watched tab and its browser deliver, as Chrome sends them, for
``tests/test_captcha_autowatch.py`` and ``tests/test_captcha_idle_watch.py``."""

from __future__ import annotations

from nodriver import cdp

from test_captcha_clicker import MAIN, _frame_json


def frame_navigated(url, frame_id="F-late", parent=MAIN):
    """``Page.frameNavigated`` for a frame that just committed *url*."""
    return cdp.page.FrameNavigated(
        frame=cdp.page.Frame.from_json(_frame_json(frame_id, url, parent)),
        type_=cdp.page.NavigationType.NAVIGATION,
    )


def target_event(kind, url, *, target_id="F-oopif", parent=MAIN, **extra):
    """``Target.targetCreated`` / ``targetInfoChanged`` for an iframe target."""
    info = cdp.target.TargetInfo(
        target_id=cdp.target.TargetID(target_id),
        type_="iframe",
        title=url,
        url=url,
        attached=False,
        can_access_opener=False,
        parent_frame_id=cdp.page.FrameId(parent),
    )
    return kind(target_info=info)
