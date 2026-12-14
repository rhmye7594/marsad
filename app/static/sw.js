/* منظومة الرصد — عامل الخدمة.
 *
 * مسؤوليته الوحيدة: استقبال إشعار Web Push وعرضه، وفتح الخبر عند الضغط عليه.
 * لا يخزّن أي صفحة ولا يعترض أي طلب، فسلوك الموقع كما هو تمامًا.
 */
'use strict';

self.addEventListener('install', function () {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('push', function (event) {
  var data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (err) {
    data = { body: event.data ? event.data.text() : '' };
  }
  var title = data.title || 'منظومة الرصد البيئي والنهري';
  var options = {
    body: data.body || '',
    icon: '/static/img/icon-192.png',
    badge: '/static/img/icon-192.png',
    dir: 'rtl',
    lang: 'ar',
    tag: data.tag || 'marsad-alert',
    renotify: true,
    data: { url: data.url || '/notifications' }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var raw = (event.notification.data && event.notification.data.url) || '/notifications';
  var target = new URL(raw, self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i += 1) {
        if (list[i].url === target && 'focus' in list[i]) {
          return list[i].focus();
        }
      }
      for (var j = 0; j < list.length; j += 1) {
        if ('navigate' in list[j] && 'focus' in list[j]) {
          return list[j].navigate(target).then(function (client) {
            return client && client.focus();
          });
        }
      }
      return self.clients.openWindow(target);
    })
  );
});
