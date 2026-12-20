// Service worker for the installable PWA and notification delivery.
// It never caches API responses or user data.

self.addEventListener('install', function() {
    self.skipWaiting();
});

self.addEventListener('activate', function(event) {
    event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', function(event) {
    if (event.request.method !== 'GET') return;
    const url = new URL(event.request.url);
    if (url.origin !== self.location.origin) return;
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/admin/') || url.pathname === '/metrics') return;
    if (event.request.mode === 'navigate') {
        event.respondWith(
            fetch(event.request).catch(function() {
                return new Response('<!doctype html><meta charset="utf-8"><title>FLAI</title><p>FLAI is offline. Reconnect to the local server and try again.</p>', {
                    status: 503,
                    headers: { 'Content-Type': 'text/html; charset=utf-8' }
                });
            })
        );
    }
});

function flaiShowNotification(payload) {
    const data = payload || {};
    const title = String(data.title || 'FLAI');
    const body = String(data.body || '');
    const url = String(data.url || '/chat');
    const options = {
        body: body,
        icon: '/static/android-chrome-192x192.png',
        badge: '/static/favicon-32x32.png',
        tag: String(data.tag || 'flai-notification'),
        renotify: true,
        data: { url: url }
    };
    return self.registration.showNotification(title, options);
}

self.addEventListener('message', function(event) {
    const data = event.data || {};
    if (data.type === 'show-notification') {
        event.waitUntil(flaiShowNotification(data));
    }
});

self.addEventListener('push', function(event) {
    let payload = { title: 'FLAI', body: '' };
    try {
        payload = event.data ? event.data.json() : payload;
    } catch (e) {
        if (event.data) payload.body = event.data.text();
    }
    event.waitUntil((async function() {
        const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
        // An open, visible app window already receives the SSE event and shows
        // its local notification; avoid a duplicate while still allowing push
        // in a hidden tab or in the background.
        if (windows.some(function(client) { return client.visibilityState === 'visible' && client.focused; })) {
            return;
        }
        await flaiShowNotification(payload);
    })());
});

self.addEventListener('notificationclick', function(event) {
    event.notification.close();
    const target = (event.notification.data && event.notification.data.url) || '/chat';
    event.waitUntil(
        self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function(clients) {
            for (const client of clients) {
                if ('focus' in client) {
                    client.focus();
                    if (client.url !== target) client.navigate(target);
                    return;
                }
            }
            return self.clients.openWindow(target);
        })
    );
});
