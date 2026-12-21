// osascript -l JavaScript confirm_delete.js COUNT TIMEOUT_SECONDS
// Waits for macOS's "… would like to delete N photos" dialog (raised by delete_helper.py's PhotoKit call) and clicks
// Delete, but only when the dialog's text contains this batch's COUNT; otherwise it clicks "Don't Allow" and fails.
// UI scripting: needs Accessibility. Which process shows the dialog, and its wording, is Phase 0 test 5's finding.
function run(argv) {
  const count = parseInt(argv[0], 10), timeout = parseInt(argv[1] || "30", 10);
  if (!(count > 0)) throw new Error("usage: confirm_delete.js COUNT TIMEOUT_SECONDS");
  const se = Application("System Events");
  const texts = el => { try { return el.staticTexts().map(t => String(t.value() || t.name() || "")); } catch (e) { return []; } };
  const deadline = Date.now() + timeout * 1000;
  while (Date.now() < deadline) {
    for (const proc of se.processes()) {
      let wins = [];
      try { wins = proc.windows(); } catch (e) { continue; }
      for (const w of wins) {
        for (const pane of [w].concat((() => { try { return w.sheets(); } catch (e) { return []; } })())) {
          let buttons = [];
          try { buttons = pane.buttons(); } catch (e) { continue; }
          const del = buttons.find(b => (b.name() || "") === "Delete");
          if (!del) continue;
          const words = texts(pane).join(" ");
          if (!/delete/i.test(words)) continue;           // some other window with a Delete button
          if (new RegExp(`\\b${count}\\b`).test(words) || (count === 1 && /\b(this|1)\b/i.test(words))) {
            del.click();
            return `confirmed deletion of ${count}`;
          }
          const no = buttons.find(b => /^(Don.t Allow|Cancel)$/.test(b.name() || ""));
          if (no) no.click();
          throw new Error(`dialog doesn't name ${count}: "${words.slice(0, 200)}"; refused`);
        }
      }
    }
    delay(0.5);
  }
  throw new Error(`no deletion dialog within ${timeout} s`);
}
