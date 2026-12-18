"""All DrissionPage imports and page effects live at this boundary."""
from pathlib import Path
import tempfile
import shutil
from .contracts import NavigationInProgress
from .special_fields import FORM_TEST_GLYPHS, HandwritingResult, play_handwriting, synthetic_handwriting
from .safety import SUBMIT, SafetyError, landing_allowed


class DrissionBrowser:
    @classmethod
    def attach_signature_test(cls, port, original):
        from DrissionPage import Chromium, ChromiumOptions
        from DrissionPage.errors import BrowserConnectError
        options = ChromiumOptions(read_file=False).set_address(f'127.0.0.1:{port}').existing_only()
        try:
            browser = Chromium(options)
        except BrowserConnectError as exc:
            raise SafetyError('No active DrissionPage browser on the specified local port') from exc
        tabs = [t for t in browser.get_tabs() if landing_allowed(original, t.url)]
        if len(tabs) != 1:
            raise SafetyError('Expected exactly one open tab on the approved test page')
        connection = cls.__new__(cls)
        connection.browser, connection.tab = browser, tabs[0]
        return connection

    def __init__(self, config: dict, runtime: Path):
        from DrissionPage import Chromium, ChromiumOptions
        self.runtime = runtime.resolve()
        temp_root = self.runtime / "tmp"
        temp_root.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="browser-", dir=temp_root)).resolve()
        self.browser = None
        options = ChromiumOptions(read_file=False)
        # auto_port also assigns its profile; tmp_path confines that profile to this task.
        options.set_tmp_path(str(self.root))
        # Stay below Windows dynamic ports and the host's excluded ranges.
        options.auto_port(scope=(16000, 45000))
        options.set_argument("--incognito")
        options.headless(False)  # Every unsuccessful form must remain available for handoff.
        if config.get("executable"):
            options.set_browser_path(config["executable"])
        options.set_timeouts(base=5, page_load=config["load_timeout_seconds"], script=10)
        options.set_pref("credentials_enable_service", False)
        options.set_pref("profile.password_manager_enabled", False)
        options.set_pref("download.default_directory", str(self.root / "downloads"))
        try:
            self.browser = Chromium(options)
            self.tab = self.browser.latest_tab
        except Exception:
            self.handoff()
            raise

    @property
    def url(self) -> str:
        return self.tab.url

    @property
    def session_id(self) -> str:
        return self.browser.id

    def open(self, url: str):
        if not self.tab.get(url, retry=0):
            raise ConnectionError("Page navigation failed")

    def watch_notices(self):
        self.js(r"""
        const messages = window.__formNotices = [];
        const observer = new MutationObserver(changes=>{
          for(const change of changes){
            for(const node of change.addedNodes){
              const text=(node.innerText||node.textContent||'').trim();
              if(text && text.length<=90 && messages.length<40 && !messages.includes(text))
                messages.push(text);
            }
          }
        });
        observer.observe(document.body,{childList:true,subtree:true});
        setTimeout(()=>observer.disconnect(),30000);
        """)

    def prepare_tab(self):
        self._standby = self.browser.new_tab()
        self.browser.activate_tab(self.tab.tab_id)

    def fresh_tab(self):
        standby = getattr(self, "_standby", None)
        if standby is None:
            self.tab = self.browser.new_tab()
        else:
            if standby.url not in ("about:blank", ""):
                raise SafetyError("预备标签页已被使用，保留现场")
            self.tab, self._standby = standby, None
            self.browser.activate_tab(self.tab.tab_id)

    def refresh(self, *, ignore_cache=False):
        self.tab.refresh(ignore_cache=ignore_cache)

    def js(self, script: str, *args):
        from DrissionPage.errors import ContextLostError
        try:
            return self.tab.run_js("return (function(){\n" + script + "\n}).apply(null,arguments[0].args);", {"args": list(args)})
        except ContextLostError as exc:
            raise NavigationInProgress("Document changed during navigation") from exc

    def input(self, selector: str, value: str):
        element = self.tab.ele(f"css:{selector}")
        element.input(value, clear=True)

    def choose(self, selector: str, checked: bool):
        self.tab.ele(f"css:{selector}").check(uncheck=not checked)

    def select(self, selector: str, values: list[str]):
        element = self.tab.ele(f"css:{selector}")
        if element.tag != "select":
            raise ValueError("Custom dropdown requires a configured platform rule or manual input")
        if element.attr("multiple") is not None:
            element.select.clear()
        element.select.by_text(values if len(values) > 1 else values[0])

    def click(self, selector: str):
        self.tab.ele(f"css:{selector}").click()

    def pointer_click(self, selector: str):
        self.tab.actions.click(self.tab.ele(f"css:{selector}"))

    def draw_form_test_handwriting(self, platform, canvas, actions, check, *, test_authorized,
                                   cursive=True, text=FORM_TEST_GLYPHS, require_authorized_landing=True,
                                   fast=False):
        """Only verified platform adapters supply a canvas and a page/overlay guard."""
        original = SUBMIT.get(platform)
        start_url = self.url
        if (test_authorized is not True
                or (require_authorized_landing
                    and (not original or not landing_allowed(original, start_url)))):
            raise SafetyError("Handwriting is limited to the authorized form test landing")

        def guard():
            if self.url != start_url or not canvas.states.is_displayed or not canvas.run_js('return this.isConnected;'):
                raise SafetyError("Signature canvas or test page changed")
            check()

        guard()
        if canvas.tag != "canvas":
            raise SafetyError("Expected a signature canvas")
        if not canvas.run_js('''
            const context = this.getContext('2d');
            if (!context || !this.width || !this.height) return false;
            const pixels = context.getImageData(0, 0, this.width, this.height).data;
            const platform = arguments[0];
            let grayGuidePixels = 0;
            for (let i = 0; i < pixels.length; i += 4) {
                if (!pixels[i+3] || (pixels[i] === 255 && pixels[i+1] === 255 && pixels[i+2] === 255)) continue;
                // Tencent draws a light gray instructional watermark into its empty bitmap.
                if (platform === 'tencent' && pixels[i] === pixels[i+1] && pixels[i] === pixels[i+2] && pixels[i] >= 127 && pixels[i] <= 192) {
                    grayGuidePixels++;
                    continue;
                }
                // Jielong's empty editor has a light tan watermark and gray rules.
                if (platform === 'jielong' && pixels[i+3] === 255 && pixels[i] >= 221 && pixels[i+1] >= 221 && pixels[i+2] >= 208 && pixels[i] >= pixels[i+1] && pixels[i+1] >= pixels[i+2]) {
                    grayGuidePixels++;
                    continue;
                }
                return false;
            }
            return grayGuidePixels <= this.width * this.height * (platform === 'jielong' ? .10 : .025);
        ''', platform):
            raise SafetyError('Signature canvas is not empty; existing content is left unchanged')
        before = canvas.run_js("return this.toDataURL();")
        result = synthetic_handwriting(text, *canvas.rect.size, test_authorized=True, cursive=cursive)
        if not result.strokes or not before or before == "data:,":
            raise SafetyError("Signature canvas could not be read or has invalid dimensions")
        if fast:
            self.tab.scroll.to_see(canvas)
            left, top = canvas.rect.viewport_location
            self._draw_fast_strokes(result, left, top)
        else:
            play_handwriting(actions, canvas, result, guard)
        guard()
        if canvas.run_js("return this.toDataURL();") in (None, "data:,", before):
            raise SafetyError("Signature canvas did not change after handwriting")

    def _draw_fast_strokes(self, result: HandwritingResult, left: float, top: float):
        dispatch = self.tab.run_cdp
        for first, *rest in result.strokes:
            x, y = left + first.x, top + first.y
            try:
                dispatch("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
                         button="left", buttons=1, clickCount=1)
                for point in rest:
                    x, y = left + point.x, top + point.y
                    dispatch("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y,
                             button="left", buttons=1)
            finally:
                dispatch("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
                         button="left", buttons=0, clickCount=1)

    def cookies(self):
        return list(self.tab.cookies(all_domains=False, all_info=True))

    def restore_cookies(self, cookies: list[dict]):
        if cookies:
            self.tab.set.cookies(cookies)

    def evidence(self, path: str) -> str:
        # Cover all visible text/control/image/canvas regions before taking any screenshot.
        marker = "__form_automation_redaction__"
        self.js("""
        const host=document.createElement('div');host.id=arguments[0];
        host.style.cssText='position:fixed;inset:0;pointer-events:none;z-index:2147483647';
        const cover=r=>{if(r.width&&r.height){const e=document.createElement('div');
        e.style.cssText=`position:fixed;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px;background:#202020`;
        host.append(e);}};
        const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);let node;
        while(node=walker.nextNode()){if(node.textContent.trim()){const r=document.createRange();r.selectNodeContents(node);for(const b of r.getClientRects())cover(b);}}
        for(const e of document.querySelectorAll('input,textarea,select,img,svg,canvas,video,iframe,[contenteditable]'))cover(e.getBoundingClientRect());
        document.documentElement.append(host);
        """, marker)
        try:
            return str(self.tab.get_screenshot(path=str(Path(path).parent), name=Path(path).name))
        finally:
            self.js("document.getElementById(arguments[0])?.remove();", marker)

    def handoff(self):
        # Leave Chromium and its isolated profile intact. The worker exits
        # without sending Browser.close or accepting any pending dialog.
        try:
            print("程序已停止操作，不会关闭浏览器。请人工核对后自行关闭。", flush=True)
        except (OSError, ValueError):
            pass  # A closed terminal must not interrupt result persistence.

    def close(self):
        if self.browser:
            try:
                self.browser.quit(timeout=5, force=True)
            finally:
                self.browser = None
        # Never delete outside this task's verified temp subtree.
        if self.root.exists() and self.runtime / "tmp" in self.root.parents:
            shutil.rmtree(self.root, ignore_errors=True)
