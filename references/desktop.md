# Desktop Apps and Browsers Without Stealing Focus

Core principle: **the user continues using the computer while workers run.** No worker may take over the mouse, keyboard, or foreground window focus without asking first.

## Priority Order

1. **Scripts and APIs (no UI at all)**
   Prefer local CLIs, REST APIs, MCP connectors, direct file access, or OS scripting (such as AppleScript/JXA on macOS) whenever an app or service can be controlled without touching the screen.

2. **Headless browser with isolated profiles (Playwright)**
   Configure Playwright MCP with `--headless` and a dedicated Chromium / Chrome for Testing binary and user-data directory per agent host (e.g., separate profiles under `~/.cache/playwright-regista*`), completely isolated from the user's personal browser.
   - Keep the separate Chromium/Chrome-for-Testing binary so background agent browsers never interfere with the user's main browser window or dock icon.
   - For sites requiring interactive sign-in, launch the dedicated profile visibly once, sign in, and close the window; headless agents then reuse the saved session invisibly.
   - Never share one browser profile across two concurrent workers: **one browser worker per profile at a time**.
   - Browser extensions attached to the user's live browser should only be used when the user's active session is genuinely required, and only after informing the user.
   - **Keep the browser binary in step with Playwright MCP.** Each Playwright MCP release expects one Chrome for Testing build; if it reports the browser as missing, run its `install-browser` command. The installer may delete older builds, so re-check any other tool pinned to a previous build afterwards.
   - **Anti-bot challenges (e.g. Cloudflare "Just a moment…") often block headless browsers and plain HTTP clients**: the page stays blank or API calls return 403 even for public pages. Do not retry in a loop. Fall back, with the user's consent, to reading the page in the user's own browser: attach through the browser automation tools when the host has granted that (for `cua-driver`, attaching to an existing profile requires starting it with `--grant existing-profile`), or, on macOS, open the URL in a new tab and read it **read-only** with AppleScript `execute javascript` (requires Chrome's "Allow JavaScript from Apple Events"). Never submit forms, accept terms, or change settings in the user's browser without asking.

3. **Background native-app automation (`cua-driver`)**
   When a native GUI app has no CLI or API, use `cua-driver` (accessibility-tree automation) to deliver clicks and keystrokes in the background without moving the user's pointer or raising windows when the app supports it.
   - **Known limits**: some background scroll/drag gestures and certain toolkits (such as Qt apps) reject background input. If an action is rejected, **never silently fall back to the real mouse**—report it and ask the user.
   - **One worker per app or window** (same ownership rule as files). Before launching parallel desktop workers, check active sessions (`cua-driver sessions`) to confirm they target different apps.
   - Ensure required OS permissions are granted (e.g., Accessibility and Screen Recording on macOS; verify with `cua-driver doctor`).
   - For full desktop isolation when needed, run GUI agents inside a dedicated virtual machine.

4. **Direct pointer/keyboard control (`computer-use`)**
   Moves the real cursor and steals focus. Treat strictly as a last resort, and **only after notifying the user**.

## Ownership in Worker Briefs

Whenever a worker drives a browser profile or desktop app, name the exact profile, app, or window in the brief's `OUTPUT` / scope section so parallel workers never collide.
