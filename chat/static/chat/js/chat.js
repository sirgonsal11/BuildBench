(() => {
  const form = document.getElementById('composer');
  const input = document.getElementById('message');
  const sendButton = document.getElementById('send');
  const thread = document.getElementById('thread');
  const emptyState = document.getElementById('empty-state');
  const sidebar = document.getElementById('sidebar');
  const menuToggle = document.getElementById('menu-toggle');
  const csrfToken = form.querySelector('[name=csrfmiddlewaretoken]').value;

  let pending = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function scrollToBottom() {
    thread.scrollTop = thread.scrollHeight;
  }

  // ---- Minimal, XSS-safe Markdown renderer (DOM nodes only, never innerHTML) ----

  const INLINE_SOURCE = [
    '(`[^`\\n]+`)',                                   // 1 code
    '(\\*\\*[^\\n]+?\\*\\*)',                         // 2 bold
    '(__[^\\n]+?__)',                                 // 3 bold
    '(\\[[^\\]\\n]+\\]\\(https?:\\/\\/[^\\s)]+\\))',  // 4 link
    '(\\*[^*\\s][^*\\n]*?\\*)',                       // 5 italic
    '((?<![A-Za-z0-9])_[^_\\s][^_\\n]*?_(?![A-Za-z0-9]))', // 6 italic
  ].join('|');

  function renderInline(parent, text) {
    let last = 0;
    // A fresh regex per call: renderInline recurses, and a shared /g regex
    // would have its lastIndex reset by the inner call (infinite loop).
    const inline = new RegExp(INLINE_SOURCE, 'g');
    let match;
    while ((match = inline.exec(text)) !== null) {
      if (match.index > last) parent.append(text.slice(last, match.index));
      const token = match[0];
      if (match[1]) {
        parent.append(el('code', null, token.slice(1, -1)));
      } else if (match[2] || match[3]) {
        const node = el('strong');
        renderInline(node, token.slice(2, -2));
        parent.append(node);
      } else if (match[4]) {
        const close = token.indexOf('](');
        const link = el('a');
        renderInline(link, token.slice(1, close));
        link.href = token.slice(close + 2, -1);
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        parent.append(link);
      } else {
        const node = el('em');
        renderInline(node, token.slice(1, -1));
        parent.append(node);
      }
      last = match.index + token.length;
    }
    if (last < text.length) parent.append(text.slice(last));
  }

  function inlineWithBreaks(parent, lines) {
    lines.forEach((line, i) => {
      if (i) parent.append(el('br'));
      renderInline(parent, line);
    });
  }

  const RE_FENCE = /^\s*```/;
  const RE_HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RE_HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  const RE_UL = /^\s*[-*+]\s+(.*)$/;
  const RE_OL = /^\s*\d+[.)]\s+(.*)$/;
  const RE_QUOTE = /^\s{0,3}>\s?(.*)$/;
  const RE_TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

  function splitRow(line) {
    let row = line.trim();
    if (row.startsWith('|')) row = row.slice(1);
    if (row.endsWith('|')) row = row.slice(0, -1);
    return row.split('|').map((cell) => cell.trim());
  }

  function isBlockStart(lines, i) {
    const line = lines[i];
    return RE_FENCE.test(line) || RE_HEADING.test(line) || RE_HR.test(line)
      || RE_UL.test(line) || RE_OL.test(line) || RE_QUOTE.test(line)
      || (line.includes('|') && i + 1 < lines.length && RE_TABLE_SEP.test(lines[i + 1])
          && lines[i + 1].includes('-'));
  }

  function renderMarkdown(source) {
    const root = el('div', 'message-body markdown');
    const lines = source.replace(/\r\n?/g, '\n').split('\n');
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (!line.trim()) { i += 1; continue; }

      if (RE_FENCE.test(line)) {
        const code = [];
        i += 1;
        while (i < lines.length && !RE_FENCE.test(lines[i])) { code.push(lines[i]); i += 1; }
        i += 1; // closing fence
        const pre = el('pre');
        pre.append(el('code', null, code.join('\n')));
        root.append(pre);
        continue;
      }

      let m = line.match(RE_HEADING);
      if (m) {
        const level = Math.min(m[1].length + 2, 6); // keep headings modest inside a chat bubble
        const heading = el(`h${level}`);
        renderInline(heading, m[2]);
        root.append(heading);
        i += 1;
        continue;
      }

      if (RE_HR.test(line)) { root.append(el('hr')); i += 1; continue; }

      if (line.includes('|') && i + 1 < lines.length && RE_TABLE_SEP.test(lines[i + 1])
          && lines[i + 1].includes('-')) {
        const table = el('table');
        const thead = el('thead');
        const headRow = el('tr');
        for (const cell of splitRow(line)) {
          const th = el('th');
          renderInline(th, cell);
          headRow.append(th);
        }
        thead.append(headRow);
        table.append(thead);
        const tbody = el('tbody');
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          const row = el('tr');
          for (const cell of splitRow(lines[i])) {
            const td = el('td');
            renderInline(td, cell);
            row.append(td);
          }
          tbody.append(row);
          i += 1;
        }
        table.append(tbody);
        const scroller = el('div', 'table-wrap');
        scroller.append(table);
        root.append(scroller);
        continue;
      }

      if (RE_UL.test(line) || RE_OL.test(line)) {
        const ordered = RE_OL.test(line) && !RE_UL.test(line);
        const list = el(ordered ? 'ol' : 'ul');
        const re = ordered ? RE_OL : RE_UL;
        while (i < lines.length && re.test(lines[i])) {
          const item = el('li');
          renderInline(item, lines[i].match(re)[1]);
          list.append(item);
          i += 1;
          // A blank line followed by another item continues the same list.
          if (i + 1 < lines.length && !lines[i].trim() && re.test(lines[i + 1])) i += 1;
        }
        root.append(list);
        continue;
      }

      if (RE_QUOTE.test(line)) {
        const quote = [];
        while (i < lines.length && RE_QUOTE.test(lines[i])) {
          quote.push(lines[i].match(RE_QUOTE)[1]);
          i += 1;
        }
        const block = el('blockquote');
        inlineWithBreaks(block, quote);
        root.append(block);
        continue;
      }

      const paragraph = [];
      while (i < lines.length && lines[i].trim() && (paragraph.length === 0 || !isBlockStart(lines, i))) {
        paragraph.push(lines[i].trim());
        i += 1;
      }
      const p = el('p');
      inlineWithBreaks(p, paragraph);
      root.append(p);
    }

    return root;
  }

  function addUserMessage(text) {
    const wrap = el('div', 'message message-user');
    wrap.append(el('div', 'message-body', text));
    thread.append(wrap);
  }

  // Resolve a source URL (absolute, or app-relative like a PDF's file view) and
  // allow only http(s), so a citation can never become a javascript: link.
  function safeHref(url) {
    if (!url) return null;
    try {
      const resolved = new URL(url, window.location.href);
      return resolved.protocol === 'http:' || resolved.protocol === 'https:' ? resolved.href : null;
    } catch {
      return null;
    }
  }

  function addAssistantMessage({
    text, sources = [], usage = null, truncated = false, category = null, error = false,
    typing = false,
  }) {
    const wrap = el('div', 'message message-assistant' + (error ? ' message-error' : ''));
    wrap.append(el('p', 'eyebrow', 'Buildbench'));

    if (typing) {
      const dots = el('div', 'typing');
      dots.setAttribute('aria-label', 'Assistant is typing');
      dots.append(el('span'), el('span'), el('span'));
      wrap.append(dots);
    } else {
      wrap.append(error ? el('div', 'message-body', text) : renderMarkdown(text));
    }

    if (sources.length) {
      const box = el('div', 'sources');
      box.append(el('p', 'sources-label', 'Sources:'));
      const list = el('ul', 'sources-list');
      for (const source of sources) {
        const item = el('li');
        item.dataset.n = source.number;  // matches the [n] citations in the reply
        item.append(el('span', 'source-title', source.title));
        const href = safeHref(source.url);
        if (href) {
          item.append(' — ');
          const link = el('a', null, href);  // show the full link, not just a label
          link.href = href;
          link.target = '_blank';
          link.rel = 'noopener';
          item.append(link);
        }
        list.append(item);
      }
      box.append(list);
      wrap.append(box);
    }

    if (truncated) {
      wrap.append(el('p', 'usage', 'This reply was cut off at the length limit.'));
    }

    if (usage) {
      wrap.append(el(
        'p',
        'usage',
        `Tokens: ${usage.input_tokens} in · ${usage.output_tokens} out · ${usage.total_tokens} total`
        + (category ? ` · Type: ${category}` : ''),
      ));
    }

    thread.append(wrap);
    return wrap;
  }

  function resizeInput() {
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight}px`;
  }

  function updateSendState() {
    sendButton.disabled = pending || !input.value.trim();
  }

  // Successful turns only: [{ role: 'user' | 'assistant', content }, ...]
  const history = [];

  async function send(text) {
    if (pending || !text) return;
    pending = true;

    emptyState.hidden = true;
    addUserMessage(text);
    input.value = '';
    resizeInput();
    updateSendState();

    const placeholder = addAssistantMessage({ typing: true });
    scrollToBottom();

    try {
      const response = await fetch(form.action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
        // The whole conversation so far is sent as context with every question.
        body: JSON.stringify({ message: text, history }),
      });
      const data = await response.json();
      placeholder.remove();

      if (!response.ok) {
        addAssistantMessage({ text: data.error || 'Something went wrong.', error: true });
      } else {
        const reply = typeof data.reply === 'string' ? data.reply : '';
        // Gemini rejects empty turns, so never put one into the context.
        if (reply.trim()) {
          history.push({ role: 'user', content: text }, { role: 'assistant', content: reply });
        }
        addAssistantMessage({
          text: reply,
          sources: data.sources,
          usage: data.usage,
          truncated: data.truncated,
          category: data.category,
        });
      }
    } catch {
      placeholder.remove();
      addAssistantMessage({ text: 'Could not reach the server. Check your connection and try again.', error: true });
    } finally {
      pending = false;
      updateSendState();
      scrollToBottom();
      input.focus();
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    send(input.value.trim());
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  input.addEventListener('input', () => {
    resizeInput();
    updateSendState();
  });

  thread.addEventListener('click', (event) => {
    const suggestion = event.target.closest('.suggestion');
    if (suggestion) send(suggestion.dataset.prompt);
  });

  document.getElementById('new-chat').addEventListener('click', () => {
    thread.querySelectorAll('.message').forEach((node) => node.remove());
    history.length = 0;  // a new conversation starts with no earlier context
    emptyState.hidden = false;
    sidebar.classList.remove('is-open');
    menuToggle.setAttribute('aria-expanded', 'false');
    input.focus();
  });

  menuToggle.addEventListener('click', (event) => {
    event.stopPropagation();
    const open = sidebar.classList.toggle('is-open');
    menuToggle.setAttribute('aria-expanded', String(open));
  });

  document.addEventListener('click', (event) => {
    if (sidebar.classList.contains('is-open') && !sidebar.contains(event.target)) {
      sidebar.classList.remove('is-open');
      menuToggle.setAttribute('aria-expanded', 'false');
    }
  });

  // A link like /?q=... (from the assembly guide) pre-fills the composer.
  const prefill = new URLSearchParams(location.search).get('q');
  if (prefill) {
    input.value = prefill.slice(0, 2000);
    resizeInput();
    input.focus();
    window.history.replaceState(null, '', location.pathname);
  }

  updateSendState();
})();
