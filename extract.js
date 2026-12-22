() => {
  // Текстовые строки страницы по порядку + ссылки + "карточка" вокруг каждой строки.
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const walk = root => {
    const out = [], w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) {
      const p = w.currentNode.parentElement;
      if (!p || p.closest('script,style,noscript,template,option,svg,iframe')) continue;
      const t = clean(w.currentNode.nodeValue);
      if (t) out.push([t, p]);
    }
    return out;
  };
  const ids = new Map(), cards = [];
  const textLen = e => clean(e.textContent).length;
  const sig = e => e.tagName + '|' + [...e.classList].slice(0, 2).join('.');
  // Строка таблицы: добавляем заголовки разделов (адрес дома) и ячейки с rowspan из строк выше.
  const rowText = tr => {
    const heads = [];
    for (let e = tr.closest('table'); e && !['MAIN','BODY'].includes(e.tagName); e = e.parentElement) {
      const h = e.querySelector('h1,h2,h3,h4');
      const t = h && !tr.contains(h) ? clean(h.textContent) : '';
      if (t && !heads.includes(t) && heads.length < 5) heads.unshift(t);
    }
    const up = [];
    for (let r = tr.previousElementSibling, n = 1; r && n < 20; r = r.previousElementSibling, n++)
      for (const c of [...r.children].reverse()) if (c.rowSpan > n && clean(c.textContent)) up.unshift(clean(c.textContent));
    return [...heads, ...up, ...[...tr.children].map(c => clean(c.textContent)).filter(Boolean)];
  };
  const cardOf = el => {
    const row = el.closest('tr');
    if (row && row.querySelector('td')) { if (textLen(row) <= 1500) return row; }
    else if (row) return null;
    for (let e = el, n = 0; e && e !== document.body && n < 14; e = e.parentElement, n++) {
      if (['MAIN','NAV','HEADER','FOOTER'].includes(e.tagName) && !e.parentElement.closest('main')) break;
      const L = textLen(e);
      if (L > 3500) break;
      if (L < 40 || ['P','SPAN','A','B','STRONG','EM','H1','H2','H3','H4','H5','H6'].includes(e.tagName) && e.tagName !== 'A') continue;
      const sib = e.parentElement ? [...e.parentElement.children].filter(x => x !== e && sig(x) === sig(e) && textLen(x) >= 40) : [];
      if (sib.length) {
        // Если вокруг есть явный элемент списка (li/article/tr), берём его целиком.
        const o = e.parentElement.closest('li,article,tr');
        if (o && textLen(o) <= 3500 && [...o.parentElement.children].some(x => x !== o && sig(x) === sig(o) && textLen(x) >= 40)) return o;
        return e;
      }
    }
    return null;
  };
  const links = e => [...new Set([...(e.matches && e.matches('a[href]') ? [e] : []), ...e.querySelectorAll('a[href]')])]
    .map(a => [clean(a.textContent) || clean(a.getAttribute('aria-label')) || '', a.href]).filter(x => /^(https?|mailto):/.test(x[1]));
  const lines = walk(document.body).map(([t, p]) => {
    const inNav = !!p.closest('nav,footer');
    const c = inNav ? null : cardOf(p);
    let id = -1;
    if (c) {
      if (!ids.has(c)) { ids.set(c, cards.length); cards.push({text: c.tagName === 'TR' ? rowText(c) : walk(c).map(x => x[0]), links: links(c), el: c}); }
      id = ids.get(c);
    }
    return {t, card: id, nav: inNav};
  });
  // Вложенные карточки сводим к внешней.
  const outer = cards.map((c, i) => {
    let best = i;
    if (c.el.tagName === 'TR') {
      // Небольшая карточка с адресом важнее строки; иначе каждая строка таблицы = отдельная квартира.
      const j = cards.findIndex(d => d.el !== c.el && d.el.tagName !== 'TR' && d.el.contains(c.el) && textLen(d.el) <= 900 &&
        /\b(street|st|avenue|ave|blvd|boulevard|road|rd|place|drive|parkway)\b/i.test(d.text.join(' ')));
      return j >= 0 ? j : i;
    }
    cards.forEach((d, j) => { if (d.el !== c.el && d.el.contains(c.el) && d.el.contains(cards[best].el)) best = j; });
    return best;
  });
  lines.forEach(l => { if (l.card >= 0) l.card = outer[l.card]; });
  return {lines, cards: cards.map(c => ({text: c.text, links: c.links})), links: links(document.body), title: document.title};
}
