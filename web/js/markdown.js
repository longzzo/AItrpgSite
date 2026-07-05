// 초미니 마크다운 렌더러 (프리뷰용): 헤딩·굵게·기울임·목록·표·구분선·문단
// 외부 의존성 없이 저작 문서(헤딩+불릿+표) 프리뷰에 필요한 만큼만 지원한다.
function renderMarkdown(md) {
  const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const inline = (s) =>
    esc(s)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\*(.+?)\*/g, "<em>$1</em>")
      .replace(/`(.+?)`/g, "<code>$1</code>");

  const lines = (md || "").split(/\r?\n/);
  const out = [];
  let listOpen = false, para = [];

  const flushPara = () => {
    if (para.length) { out.push("<p>" + inline(para.join(" ")) + "</p>"); para = []; }
  };
  const closeList = () => { if (listOpen) { out.push("</ul>"); listOpen = false; } };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    const li = line.match(/^\s*[-*]\s+(.*)$/);
    const isTableRow = /^\s*\|.*\|\s*$/.test(line);

    if (isTableRow) {
      flushPara(); closeList();
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
        i++;
      }
      i--;
      let html = "<table>";
      rows.forEach((cells, idx) => {
        if (idx === 1 && cells.every((c) => /^[:\s-]+$/.test(c))) return; // 구분행
        const tag = idx === 0 ? "th" : "td";
        html += "<tr>" + cells.map((c) => `<${tag}>${inline(c)}</${tag}>`).join("") + "</tr>";
      });
      out.push(html + "</table>");
    } else if (h) {
      flushPara(); closeList();
      const lvl = h[1].length;
      out.push(`<h${lvl}>${inline(h[2])}</h${lvl}>`);
    } else if (li) {
      flushPara();
      if (!listOpen) { out.push("<ul>"); listOpen = true; }
      out.push("<li>" + inline(li[1]) + "</li>");
    } else if (/^\s*---+\s*$/.test(line)) {
      flushPara(); closeList(); out.push("<hr>");
    } else if (!line.trim()) {
      flushPara(); closeList();
    } else {
      para.push(line.trim());
    }
  }
  flushPara(); closeList();
  return out.join("\n");
}
