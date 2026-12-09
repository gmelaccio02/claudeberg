#!/usr/bin/env python3
"""Reproducible screenshot generator for the web panel (demo mode, English)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import pannello_server  # noqa: E402

OUT_DIR = REPO_ROOT / "docs" / "img"
MAX_HEIGHT = 2400
VIEWPORT_W = 1440
VIEWPORT_H = 900

NODE_SCRIPT = r"""
const { chromium } = require('playwright');
const path = require('path');

(async () => {
  const url = process.argv[2];
  const outDir = process.argv[3];
  const maxH = parseInt(process.argv[4], 10) || 2400;

  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
  });
  const page = await context.newPage();

  await page.goto(url, { waitUntil: 'networkidle' });
  await page.waitForSelector('#tab-panoramica', { timeout: 15000 });
  // Ensure English is active
  const langEn = await page.$('#lang-en');
  if (langEn) {
    await langEn.click();
    await page.waitForTimeout(300);
  }

  async function snap(name, full = true) {
    const outPath = path.join(outDir, `panel-${name}.png`);
    if (full) {
      const h = await page.evaluate(() => document.documentElement.scrollHeight);
      if (h > maxH) {
        await page.screenshot({
          path: outPath,
          clip: { x: 0, y: 0, width: 1440, height: maxH },
        });
      } else {
        await page.screenshot({ path: outPath, fullPage: true });
      }
    } else {
      await page.screenshot({ path: outPath, fullPage: false });
    }
    console.log('Saved', outPath);
  }

  const tabs = [
    ['overview', '#tab-panoramica'],
    ['workers', '#tab-operai'],
    ['models', '#tab-modelli'],
    ['routing', '#tab-instradamento'],
    ['director', '#tab-regista'],
    ['log', '#tab-registro'],
    ['inventory', '#tab-inventario'],
    ['advanced', '#tab-avanzato'],
  ];

  for (const [name, sel] of tabs) {
    await page.click(sel);
    await page.waitForTimeout(450);
    await snap(name, true);
  }

  // Routing simulator inside Models tab
  await page.click('#tab-modelli');
  await page.waitForTimeout(300);
  const btn = await page.$('#modprova-btn');
  if (btn) {
    await btn.click();
    await page.waitForSelector('#modprova-out table', { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(300);
    await page.evaluate(() => {
      const el = document.querySelector('#modprova-out');
      if (el) el.scrollIntoView({ behavior: 'instant', block: 'center' });
    });
    await page.waitForTimeout(200);
  }
  await snap('routing-simulator', false);

  await browser.close();
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


def _find_node_path() -> str:
    paths = []
    npx_dir = Path.home() / ".npm" / "_npx"
    if npx_dir.is_dir():
        for nm in sorted(npx_dir.glob("*/node_modules")):
            if (nm / "playwright").is_dir():
                paths.append(str(nm))
    if os.environ.get("NODE_PATH"):
        paths.append(os.environ["NODE_PATH"])
    return os.pathsep.join(paths)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    srv = pannello_server.crea_server(porta=0, demo=True)
    port = srv.server_port
    token = srv.regista_token
    demo_dir = getattr(srv, "demo_dir", None)

    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}/#t={token}"
    tmp_js = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(NODE_SCRIPT)
            tmp_js = f.name

        env = os.environ.copy()
        node_path = _find_node_path()
        if node_path:
            env["NODE_PATH"] = node_path

        res = subprocess.run(
            ["node", tmp_js, url, str(OUT_DIR), str(MAX_HEIGHT)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if res.stdout:
            print(res.stdout.strip())
        if res.stderr:
            print(res.stderr.strip(), file=sys.stderr)
        return res.returncode
    finally:
        srv.shutdown()
        srv.server_close()
        if tmp_js and os.path.exists(tmp_js):
            os.unlink(tmp_js)
        if demo_dir and os.path.isdir(demo_dir):
            shutil.rmtree(demo_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
