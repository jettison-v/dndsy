// askdnd's service worker (Roadmap item 49, step 6; app/fft/push.py): only pushes. A push shows its notification, and
// tapping it opens the card it's about (its url), in askdnd's window if one is open. No caching: every page is the
// server's, as without it.
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = {}; }
  e.waitUntil(self.registration.showNotification(d.title || 'askdnd', {
    body: d.body || '', tag: d.tag || 'askdnd', data: { url: d.url || '/manage/for-you' },
    icon: '/static/icons/android-chrome-192x192.png', badge: '/static/icons/favicon-32x32.png',
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || '/manage/for-you', self.location.origin);
  if (url.origin !== self.location.origin) return;  // (only askdnd's own pages)
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(wins => {
    const win = wins.find(w => new URL(w.url).origin === url.origin);
    return win ? win.navigate(url.href).then(w => (w || win).focus()) : self.clients.openWindow(url.href);
  }));
});
