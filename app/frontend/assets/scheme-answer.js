(function (root) {
  "use strict";
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g,
    (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));

  function normalize(text) {
    return String(text ?? "").replace(/\r\n?/g, "\n").replace(/<br\s*\/?>/gi, " · ")
      .replace(/\s+---+\s+(?=#{1,6}\s)/g, "\n\n")
      .replace(/([^\n])\s+(#{1,6}\s+(?:\d+[.)]\s*)?)/g, "$1\n$2")
      .replace(/^\s*\[OK\]\s*/i, "");
  }

  function inline(text) {
    let value = escape(text);
    value = value.replace(/\*\*([^*\n]+)\*\*|__([^_\n]+)__/g, (_, a, b) => `<strong>${a || b}</strong>`);
    value = value.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    return value.replace(/\*{1,2}|`/g, "");
  }

  function undecorated(text) {
    return text.replace(/[*_`]/g, "").replace(/^[^\p{L}\p{N}]+/u, "").trim();
  }

  function heading(line) {
    const markdown = /^\s*#{1,6}\s+/.test(line);
    const clean = undecorated(line).replace(/^\d+[.)]\s*/, "");
    const colon = clean.match(/^([^:：]+)[:：]\s*(.*)$/u);
    const title = (colon ? colon[1] : clean).trim();
    const kinds = [
      ["scheme", /^(?:scheme(?: name)?|योजना(?: का नाम)?)$/i],
      ["overview", /^(?:objective|overview|purpose|aim|primary goal|key objectives?|उद्देश्य|संक्षिप्त विवरण)$/i],
      ["benefits", /^(?:main benefits|key benefits|benefits?|मुख्य लाभ|लाभ)$/i],
      ["eligibility", /^(?:eligibility(?: criteria)?|criteria|पात्रता(?: मानदंड)?)$/i],
      ["documents", /^(?:documents?(?: required)?|required documents?|(?:आवश्यक )?दस्तावेज़?)$/i],
      ["process", /^(?:application process|how to apply|process|आवेदन प्रक्रिया|आवेदन कैसे करें|प्रक्रिया)$/i],
    ];
    const kind = kinds.find(([, pattern]) => pattern.test(title));
    if (kind) return { kind: kind[0], title, body: colon ? colon[2] : "" };
    if (markdown) return { kind: "section", title: clean, body: "" };
    return null;
  }

  const tableRule = (line) => /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line || "");
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").slice(0, 12).map((cell) => cell.trim());

  function render(text) {
    const lines = normalize(text).split("\n");
    const blocks = [];
    let paragraphs = [], bullets = [], hasTitle = false;
    function flush() {
      if (paragraphs.length) blocks.push(`<p class="assistant-response-text">${inline(paragraphs.join(" "))}</p>`);
      if (bullets.length) blocks.push(`<ul class="assistant-response-list">${bullets.map((item) => `<li>${inline(item)}</li>`).join("")}</ul>`);
      paragraphs = []; bullets = [];
    }
    for (let index = 0; index < lines.length; index++) {
      const line = lines[index].trim();
      if (!line) { flush(); continue; }
      if (/^(?:[-*_]\s*){3,}$|^s:\*{0,2}$|^```/i.test(line)) { flush(); continue; }
      if (line.includes("|") && tableRule(lines[index + 1])) {
        flush();
        const headers = cells(line), rows = [];
        index += 2;
        while (index < lines.length && lines[index].trim() && lines[index].includes("|")) {
          const row = cells(lines[index++]);
          rows.push(`<tr>${headers.map((_, column) => `<td>${inline(row[column] || "")}</td>`).join("")}</tr>`);
        }
        index--;
        blocks.push(`<div class="assistant-table-scroll" tabindex="0" role="region" aria-label="Scheme details table"><table><thead><tr>${headers.map((cell) => `<th scope="col">${inline(cell)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
        continue;
      }
      const found = heading(line);
      if (found) {
        flush();
        const nextIndex = lines.findIndex((item, position) => position > index && item.trim());
        const next = nextIndex >= 0 ? lines[nextIndex].trim() : "";
        if (!found.body && found.kind !== "scheme" && (!next || heading(next))) continue;
        if (["documents", "process"].includes(found.kind) && !found.body && /^(?:not available|not provided|n\/?a)\.?$/i.test(undecorated(next))) {
          index = nextIndex;
          continue;
        }
        if (found.kind === "scheme" && found.body) {
          blocks.push(`<h3 class="assistant-scheme-title">${inline(found.body.replace(/^(?:(?:central|state)\s+)?scheme\s+[a-z]*\d+\s*[:：–—-]\s*/i, ""))}</h3>`);
          hasTitle = true;
        } else if (!hasTitle && found.kind === "section" && /scheme|yojana|योजना/i.test(found.title)) {
          blocks.push(`<h3 class="assistant-scheme-title">${inline(found.title)}</h3>`);
          hasTitle = true;
        } else {
          if (found.body && /^(?:not available|not provided|n\/?a)\.?$/i.test(found.body)) continue;
          blocks.push(`<h4 class="assistant-response-title">${inline(found.title)}</h4>`);
          if (found.body) paragraphs.push(found.body);
        }
        continue;
      }
      const bullet = line.match(/^(?:[-*•▪◦]|\d+[.)])\s+(.+)$/u);
      if (bullet) {
        if (paragraphs.length) flush();
        bullets.push(bullet[1]);
      } else {
        if (bullets.length) flush();
        const title = undecorated(line).replace(/^(?:(?:central|state)\s+)?scheme\s+[a-z]*\d+\s*[:：–—-]\s*/i, "");
        if (!hasTitle && blocks.length === 0 && title.length <= 160 && /\bschemes?\b|\byojana\b|योजना/i.test(title) && !/[.!?।]$/.test(title)) {
          blocks.push(`<h3 class="assistant-scheme-title">${inline(title)}</h3>`);
          hasTitle = true;
        } else paragraphs.push(line);
      }
    }
    flush();
    return blocks.join("");
  }

  function plainText(text) {
    return normalize(text).split("\n").filter((line) => !tableRule(line) && !/^\s*[-*_]{3,}\s*$/.test(line))
      .map((line) => line.replace(/^[#\s]+/, "").replace(/[*_`]/g, "").replace(/\|/g, " · ")).join("\n").trim();
  }
  const api = { render, plainText };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.GramSevakSchemeAnswer = api;
})(typeof window !== "undefined" ? window : globalThis);
