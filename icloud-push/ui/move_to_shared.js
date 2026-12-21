// osascript -l JavaScript move_to_shared.js ALBUM COUNT
// Photos: open ALBUM, select all, Image → "Move N Items to Shared Library", confirm. UI scripting (System Events):
// needs Accessibility for the process running icloud-push. Menu titles are English; Phase 0 test 4 confirms them on
// this Mac and macOS version. The caller re-reads every item's Shared Library flag: this script's word is not trusted.
function run(argv) {
  const album = argv[0], expected = parseInt(argv[1], 10);
  if (!album || !(expected > 0)) throw new Error("usage: move_to_shared.js ALBUM COUNT");
  const photos = Application("Photos");
  photos.activate();
  const target = photos.albums.whose({ name: album });
  if (target.length !== 1) throw new Error(`album "${album}" not found exactly once`);
  photos.spotlight(target[0]);                     // shows the album in Photos' window
  delay(2);
  const se = Application("System Events");
  const proc = se.processes.byName("Photos");
  se.keystroke("a", { using: "command down" });    // Select All in the album
  delay(1);
  const image = proc.menuBars[0].menuBarItems.byName("Image").menus[0];
  const item = image.menuItems().find(m => /^Move .* to Shared Library/.test(m.name() || ""));
  if (!item) throw new Error("menu item 'Move … to Shared Library' not found (not in a Shared Library, or renamed)");
  if (!item.enabled()) throw new Error("'Move to Shared Library' is disabled: nothing selected, or all already moved");
  item.click();
  delay(2);
  // A confirmation sheet may follow ("Move N items?"): press its default "Move" button if present
  for (const w of proc.windows()) {
    for (const s of w.sheets()) {
      const b = s.buttons().find(x => /^Move/.test(x.name() || ""));
      if (b) { b.click(); delay(2); }
    }
  }
  return `asked Photos to move the selection of "${album}" (${expected} expected)`;
}
