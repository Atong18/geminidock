// The message box of the new Gemini page undoes text that arrives through UI Automation. This adds a plain,
// invisible text field that accepts it, and types whatever is put there into the real box. A value that starts with
// ATTACH is a file instead: it is handed to the page the way a pasted file is. It never presses send.
(() => {
  const ID = "geminidock-relay";
  const ATTACH = "geminidock-file:";
  if (document.getElementById(ID)) return;
  const relay = document.createElement("textarea");
  relay.id = ID;
  relay.tabIndex = -1;
  relay.autocomplete = "off";
  relay.spellcheck = false;
  relay.setAttribute("aria-label", "GeminiDock relay, takes files"); // read by GeminiDock: older versions only took text
  relay.style.cssText = "position:fixed;left:0;bottom:0;width:4px;height:4px;padding:0;border:0;opacity:0;resize:none;pointer-events:none";

  // Compared line by line: some ways of typing join all lines into one, which would ruin code.
  const lines = (s) => s.replace(/[\u200b\ufeff]/g, "").replace(/\u00a0/g, " ").split("\n").map((l) => l.trimEnd()).filter(Boolean).join("\n");
  const boxes = () => [...document.querySelectorAll('[contenteditable="true"][role="textbox"], [contenteditable="true"][aria-label]')];
  const pause = (ms) => new Promise((r) => setTimeout(r, ms));

  async function fill(text) {
    const box = boxes().filter((b) => b.getClientRects().length).pop();
    if (!box) return;
    const holds = () => lines(box.innerText) === lines(text);
    const select = async () => {
      box.focus({ preventScroll: true });
      getSelection().selectAllChildren(box);
      await pause(30); // the editor takes note of a new selection a moment later
    };
    const event = { bubbles: true, cancelable: true };
    const data = new DataTransfer();
    data.setData("text/plain", text);
    const input = (inputType, more) => box.dispatchEvent(new InputEvent("beforeinput", { ...event, inputType, ...more }));
    const ways = text
      ? [
          () => input("insertText", { data: text }), // keeps every line, is fast, and is not taken for a long paste to attach
          () => box.dispatchEvent(new ClipboardEvent("paste", { ...event, clipboardData: data })),
        ]
      : [() => input("deleteContentBackward"), () => document.execCommand("delete")];
    for (const way of ways) {
      if (holds()) return;
      await select();
      const before = box.innerText;
      way();
      // Another way is only tried if this one did nothing at all; two at once would leave the text in there twice.
      for (let n = 0; n < 20 && !holds(); n++) await pause(50);
      if (box.innerText !== before) return;
    }
  }

  const shown = (name) => {
    const stem = name.replace(/\.\w+$/, "");
    return document.body.innerText.includes(stem) || [...document.querySelectorAll("[aria-label], [title]")].some((e) => e.id !== ID && ((e.getAttribute("aria-label") || "") + (e.title || "")).includes(stem));
  };

  async function hand({ name, text }) {
    if (shown(name)) return;
    const box = boxes().filter((b) => b.getClientRects().length).pop();
    if (!box) return;
    const data = new DataTransfer();
    data.items.add(new File([text], name, { type: "text/markdown" }));
    const event = { bubbles: true, cancelable: true, composed: true };
    const drag = (type) => box.dispatchEvent(new DragEvent(type, { ...event, dataTransfer: data }));
    const ways = [
      () => box.dispatchEvent(new ClipboardEvent("paste", { ...event, clipboardData: data })),
      () => ["dragenter", "dragover", "drop"].forEach(drag),
      () => {
        const input = document.querySelector('input[type="file"]');
        if (!input) return;
        input.files = data.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
      },
    ];
    for (const way of ways) {
      box.focus({ preventScroll: true });
      way();
      for (let n = 0; n < 30; n++) {
        await pause(100);
        if (shown(name)) return;
      }
    }
  }

  let queue = Promise.resolve();
  relay.addEventListener("input", () => {
    const text = relay.value.trim() ? relay.value : ""; // blanks mean "clear the box": an empty value would fire no event
    relay.value = ""; // it has served its purpose; whoever reads the page need not read the text twice
    queue = queue.then(() => (text.startsWith(ATTACH) ? hand(JSON.parse(text.slice(ATTACH.length))) : fill(text))).catch(() => {});
  });
  const attach = () => relay.isConnected || document.body.appendChild(relay);
  attach();
  new MutationObserver(attach).observe(document.body, { childList: true });
})();
