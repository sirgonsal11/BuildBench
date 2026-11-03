(() => {
  const form = document.getElementById('composer');
  const input = document.getElementById('message');
  const sendButton = document.getElementById('send');
  const thread = document.getElementById('thread');
  const emptyState = document.getElementById('empty-state');
  const sidebar = document.getElementById('sidebar');
  const menuToggle = document.getElementById('menu-toggle');
  const csrfToken = form.querySelector('[name=csrfmiddlewaretoken]').value;

  let history = [];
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

  function addUserMessage(text) {
    const wrap = el('div', 'message message-user');
    wrap.append(el('div', 'message-body', text));
    thread.append(wrap);
  }

  function addAssistantMessage({ text, sources = [], error = false, typing = false }) {
    const wrap = el('div', 'message message-assistant' + (error ? ' message-error' : ''));
    wrap.append(el('p', 'eyebrow', 'Buildbench'));

    if (typing) {
      const dots = el('div', 'typing');
      dots.setAttribute('aria-label', 'Assistant is typing');
      dots.append(el('span'), el('span'), el('span'));
      wrap.append(dots);
    } else {
      wrap.append(el('div', 'message-body', text));
    }

    if (sources.length) {
      const list = el('ol', 'sources');
      for (const source of sources) {
        const item = el('li');
        if (source.url) {
          const link = el('a', null, source.title || source.url);
          link.href = source.url;
          link.target = '_blank';
          link.rel = 'noopener';
          item.append(link);
        } else {
          item.textContent = source.title;
        }
        list.append(item);
      }
      wrap.append(list);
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
        body: JSON.stringify({ message: text, history }),
      });
      const data = await response.json();
      placeholder.remove();

      if (!response.ok) {
        addAssistantMessage({ text: data.error || 'Something went wrong.', error: true });
      } else {
        addAssistantMessage({ text: data.reply, sources: data.sources });
        history.push({ role: 'user', content: text }, { role: 'assistant', content: data.reply });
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
    history = [];
    thread.querySelectorAll('.message').forEach((node) => node.remove());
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

  updateSendState();
})();
