#!/usr/bin/env python3
"""Lock the Grafana kiosk to scroll-only via Chrome DevTools Protocol.

Injects JS into the visible Grafana tab that:
  - swallows every tap, click, long-press and hover before Grafana sees it
    (so legend entries can't be toggled, panels can't be opened, graphs
    can't be zoomed, links can't be followed)
  - turns a finger drag into vertical scrolling of the dashboard

The touchscreen reaches Chromium as mouse events, so the lock works on
mouse/pointer events in the capture phase on `window`, which runs before
any of Grafana's (React's) own handlers.

Safe to run repeatedly: it does nothing if the lock is already active.
Run at boot by start-grafana-browser.sh and every minute from cron, so the
lock comes back after the page is reloaded.
"""

import json
import asyncio
import sys
import time
import urllib.request

import websockets

JS_CODE = r'''(function() {
    if (window.__kioskLock) return "already";
    window.__kioskLock = true;

    // The dashboard's scroll container (Grafana 8 uses .scrollbar-view).
    function scroller() {
        var best = null;
        document.querySelectorAll(".scrollbar-view").forEach(function(el) {
            if (el.scrollHeight > el.clientHeight + 10 &&
                (!best || el.scrollHeight > best.scrollHeight)) best = el;
        });
        return best;
    }

    function swallow(e) {
        e.stopPropagation();
        e.stopImmediatePropagation();
    }

    var drag = null;

    window.addEventListener("mousedown", function(e) {
        swallow(e);
        e.preventDefault();  // no text selection / focus
        var el = scroller();
        drag = el ? {el: el, y: e.clientY, top: el.scrollTop} : null;
    }, true);

    window.addEventListener("mousemove", function(e) {
        swallow(e);  // also kills hover tooltips and crosshairs
        if (drag) {
            drag.el.scrollTop = drag.top + (drag.y - e.clientY);
            e.preventDefault();
        }
    }, true);

    window.addEventListener("mouseup", function(e) {
        swallow(e);
        drag = null;
    }, true);

    // Everything else Grafana could react to: swallow it.
    ["pointerdown", "pointermove", "pointerup", "pointerover", "pointerout",
     "pointerenter", "pointerleave", "mouseover", "mouseout", "mouseenter",
     "mouseleave", "touchstart", "touchmove", "touchend"
    ].forEach(function(type) {
        window.addEventListener(type, swallow, true);
    });

    // These also get their default action cancelled.
    ["click", "dblclick", "auxclick", "contextmenu", "dragstart", "selectstart"
    ].forEach(function(type) {
        window.addEventListener(type, function(e) {
            swallow(e);
            e.preventDefault();
        }, true);
    });

    var s = scroller();
    return "locked, scrollH=" + (s ? s.scrollHeight : "none yet");
})()'''


async def evaluate(ws_url, expression):
    async with websockets.connect(ws_url, max_size=None) as ws:
        await ws.send(json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": expression},
        }))
        resp = json.loads(await ws.recv())
        return resp.get("result", {}).get("result", {}).get("value")


def grafana_pages():
    data = urllib.request.urlopen("http://localhost:9222/json", timeout=5).read()
    return [p for p in json.loads(data)
            if p.get("type") == "page" and "localhost:3000" in p.get("url", "")]


def main():
    quiet = "--quiet" in sys.argv  # cron mode: only print when injecting
    loop = asyncio.get_event_loop()
    for attempt in range(5):
        try:
            pages = grafana_pages()
            if not pages:
                raise RuntimeError("no Grafana tab yet")
            for p in pages:
                result = loop.run_until_complete(
                    evaluate(p["webSocketDebuggerUrl"], JS_CODE))
                if not (quiet and result == "already"):
                    print("{} kiosk-lock {}: {}".format(
                        time.strftime("%Y-%m-%d %H:%M:%S"), p["id"][:8], result))
            return
        except Exception as e:
            if quiet:
                return  # cron runs again in a minute
            print("kiosk-lock: attempt {} failed: {}".format(attempt + 1, e))
            time.sleep(5)


if __name__ == "__main__":
    main()
