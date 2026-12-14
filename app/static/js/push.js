/* تفعيل إشعارات Web Push من صفحة الإشعارات.
 *
 * لا شيء هنا يعمل من تلقاء نفسه: التفعيل يحدث فقط عندما يضغط المستخدم الزر،
 * ثم يُسجَّل الاشتراك (endpoint + المفتاحان) في /api/push/subscribe.
 */
(function () {
  'use strict';

  var button = document.getElementById('enable-push');
  if (!button) {
    return;
  }
  var status = document.getElementById('push-status');
  var testButton = document.getElementById('test-push');
  var publicKey = button.getAttribute('data-key') || '';

  function say(message, tone) {
    if (!status) {
      return;
    }
    status.textContent = message;
    status.style.color = tone === 'error' ? '#c0392b' : tone === 'ok' ? '#1e7a52' : '';
  }

  function supported() {
    return (
      'serviceWorker' in navigator &&
      'PushManager' in window &&
      'Notification' in window &&
      window.isSecureContext
    );
  }

  function keyBytes(base64) {
    var padded = (base64 + '='.repeat((4 - (base64.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
    var raw = window.atob(padded);
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) {
      bytes[i] = raw.charCodeAt(i);
    }
    return bytes;
  }

  function registerWorker() {
    return navigator.serviceWorker.register('/sw.js', { scope: '/' });
  }

  function saveSubscription(subscription) {
    var body = subscription.toJSON ? subscription.toJSON() : subscription;
    return fetch('/api/push/subscribe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        endpoint: body.endpoint,
        keys: { p256dh: body.keys.p256dh, auth: body.keys.auth }
      })
    }).then(function (response) {
      if (!response.ok) {
        throw new Error('subscribe failed: ' + response.status);
      }
      return response.json();
    });
  }

  function enable() {
    button.disabled = true;
    say('جارٍ التفعيل…');
    registerWorker()
      .then(function (registration) {
        return registration.pushManager.getSubscription().then(function (existing) {
          if (existing) {
            return existing;
          }
          return registration.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: keyBytes(publicKey)
          });
        });
      })
      .then(saveSubscription)
      .then(function () {
        say('الإشعارات مفعّلة على هذا الجهاز.', 'ok');
        button.textContent = 'الإشعارات مفعّلة';
        if (testButton) {
          testButton.style.display = '';
        }
      })
      .catch(function (error) {
        var denied = window.Notification && window.Notification.permission === 'denied';
        say(
          denied
            ? 'المتصفح رفض الإشعارات. افتح إعدادات الموقع في المتصفح واسمح بالإشعارات ثم أعد المحاولة.'
            : 'لم يتم التفعيل. تأكد من الاتصال ثم أعد المحاولة.',
          'error'
        );
        button.disabled = false;
        if (window.console && console.warn) {
          console.warn('[push]', error);
        }
      });
  }

  function sendTest() {
    testButton.disabled = true;
    say('جارٍ إرسال الإشعار التجريبي…');
    fetch('/api/push/test', { method: 'POST', headers: { 'Content-Type': 'application/json' } })
      .then(function (response) {
        return response.json().then(function (data) {
          return { ok: response.ok, data: data };
        });
      })
      .then(function (result) {
        if (result.ok && result.data && result.data.sent > 0) {
          say('تم إرسال الإشعار التجريبي. لو لم يظهر، راجع إعدادات الإشعارات في الهاتف.', 'ok');
        } else {
          say('لم يُرسل الإشعار. أعد التفعيل من هذا الجهاز ثم حاول مرة أخرى.', 'error');
        }
      })
      .catch(function () {
        say('تعذّر إرسال الإشعار التجريبي.', 'error');
      })
      .then(function () {
        testButton.disabled = false;
      });
  }

  if (!publicKey) {
    button.disabled = true;
    say('الإشعارات غير مهيّأة على الخادم بعد.', 'error');
    return;
  }
  if (!supported()) {
    button.disabled = true;
    say(
      window.isSecureContext
        ? 'هذا المتصفح لا يدعم إشعارات الويب. جرّب كروم على أندرويد، أو أضف الموقع إلى الشاشة الرئيسية على الآيفون.'
        : 'الإشعارات تحتاج اتصالًا آمنًا (HTTPS).',
      'error'
    );
    return;
  }

  button.addEventListener('click', enable);
  if (testButton) {
    testButton.addEventListener('click', sendTest);
  }

  registerWorker()
    .then(function (registration) {
      return registration.pushManager.getSubscription();
    })
    .then(function (existing) {
      if (existing) {
        button.textContent = 'الإشعارات مفعّلة';
        if (testButton) {
          testButton.style.display = '';
        }
        say('الإشعارات مفعّلة على هذا الجهاز.', 'ok');
      } else if (window.Notification && window.Notification.permission === 'granted') {
        say('الإذن ممنوح، اضغط الزر لربط هذا الجهاز بالتنبيهات.');
      } else {
        say('اضغط الزر مرة واحدة لتفعيل التنبيهات على هذا الهاتف.');
      }
    })
    .catch(function () {
      say('تعذّر تحميل عامل الخدمة. أعد تحميل الصفحة.', 'error');
    });
})();
