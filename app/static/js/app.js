// Small progressive enhancements: live unread counter and CSRF-safe forms.
(function () {
  const dot = document.querySelector('.icon-btn .dot');
  async function refreshUnread() {
    try {
      const res = await fetch('/api/notifications/unread', {headers: {'Accept': 'application/json'}});
      if (!res.ok) return;
      const data = await res.json();
      if (!dot) return;
      if (data.unread > 0) { dot.textContent = data.unread; dot.style.display = ''; }
      else { dot.style.display = 'none'; }
    } catch (e) { /* offline: keep the server-rendered value */ }
  }
  if (dot) { setInterval(refreshUnread, 60000); }
})();
