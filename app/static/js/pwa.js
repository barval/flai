// app/static/js/pwa.js
// Registers the installable PWA service worker and exposes local notifications.
(function() {
    const pwaSupported = 'serviceWorker' in navigator;

    async function registerServiceWorker() {
        if (!pwaSupported) return null;
        try {
            return await navigator.serviceWorker.register('/sw.js', { scope: '/' });
        } catch (e) {
            if (window.DEBUG_JS) console.warn('PWA service worker registration failed:', e);
            return null;
        }
    }

    function notificationPermission() {
        if (!('Notification' in window)) return 'unsupported';
        return Notification.permission;
    }

    async function showNotification(title, body, options) {
        if (notificationPermission() !== 'granted') return false;
        const payload = {
            type: 'show-notification',
            title: title || 'FLAI',
            body: body || '',
            url: (options && options.url) || '/chat',
            tag: (options && options.tag) || 'flai-notification'
        };
        try {
            if (pwaSupported) {
                const registration = await navigator.serviceWorker.ready;
                if (registration.active) {
                    registration.active.postMessage(payload);
                    return true;
                }
            }
            new Notification(payload.title, { body: payload.body, icon: '/static/android-chrome-192x192.png' });
            return true;
        } catch (e) {
            return false;
        }
    }

    async function enableNotifications() {
        if (!('Notification' in window)) return 'unsupported';
        if (Notification.permission === 'granted') return 'granted';
        if (Notification.permission === 'denied') return 'denied';
        try {
            return await Notification.requestPermission();
        } catch (e) {
            return 'denied';
        }
    }

    window.flaiNotifications = {
        supported: () => notificationPermission() !== 'unsupported',
        permission: notificationPermission,
        enable: enableNotifications,
        notify: showNotification
    };

    function updateNotificationButton() {
        const button = document.getElementById('enable-notifications-button');
        if (!button) return;
        if (notificationPermission() === 'unsupported') {
            button.hidden = true;
            return;
        }
        if (notificationPermission() === 'granted') {
            button.textContent = button.dataset.enabledLabel || button.textContent;
            button.disabled = true;
        } else if (notificationPermission() === 'denied') {
            button.textContent = button.dataset.blockedLabel || button.textContent;
            button.disabled = true;
        }
    }

    document.addEventListener('DOMContentLoaded', function() {
        registerServiceWorker();
        const button = document.getElementById('enable-notifications-button');
        if (button) {
            updateNotificationButton();
            button.addEventListener('click', function() {
                enableNotifications().then(function(permission) {
                    updateNotificationButton();
                    if (permission === 'granted' && typeof window.showToast === 'function') {
                        window.showToast(button.dataset.successLabel || '');
                    }
                });
            });
        }
    });
})();
