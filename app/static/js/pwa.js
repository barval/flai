// app/static/js/pwa.js
// Registers the installable PWA service worker and exposes local notifications
// plus optional background Web Push subscriptions.
(function() {
    const pwaSupported = 'serviceWorker' in navigator;
    let serviceWorkerPromise = null;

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

    function pushSupported() {
        return Boolean(
            window.isSecureContext
            && pwaSupported
            && 'PushManager' in window
            && notificationPermission() !== 'unsupported'
        );
    }

    function pushRequest(url, options) {
        if (typeof window.fetchWithCSRF === 'function') return window.fetchWithCSRF(url, options);
        return fetch(url, Object.assign({ credentials: 'same-origin' }, options || {}));
    }

    function urlBase64ToUint8Array(base64String) {
        const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
        const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
        const raw = atob(base64);
        const output = new Uint8Array(raw.length);
        for (let i = 0; i < raw.length; i += 1) output[i] = raw.charCodeAt(i);
        return output;
    }

    function setPushStatus(text) {
        const status = document.getElementById('push-status');
        if (!status) return;
        status.hidden = !text;
        status.textContent = text || '';
    }

    async function pushRegistration() {
        if (!pwaSupported) return null;
        serviceWorkerPromise = serviceWorkerPromise || registerServiceWorker();
        try {
            return await navigator.serviceWorker.ready;
        } catch (e) {
            return null;
        }
    }

    async function currentPushSubscription() {
        const registration = await pushRegistration();
        if (!registration || !registration.pushManager) return null;
        try {
            return await registration.pushManager.getSubscription();
        } catch (e) {
            return null;
        }
    }

    async function updatePushButton() {
        const button = document.getElementById('enable-push-button');
        const section = document.getElementById('push-section');
        if (!button || !section) return;
        if (!pushSupported()) {
            button.disabled = true;
            button.textContent = section.dataset.unsupportedLabel || button.textContent;
            setPushStatus('');
            return;
        }
        const subscription = await currentPushSubscription();
        button.disabled = false;
        button.dataset.subscribed = subscription ? 'true' : 'false';
        if (subscription) {
            button.textContent = section.dataset.disableLabel || button.textContent;
            setPushStatus(section.dataset.enabledLabel || '');
        } else {
            button.textContent = section.dataset.enableLabel || button.textContent;
            setPushStatus('');
        }
    }

    async function enableBackgroundPush() {
        const section = document.getElementById('push-section');
        const button = document.getElementById('enable-push-button');
        if (!section || !button) return;
        if (!pushSupported()) {
            setPushStatus(section.dataset.unsupportedLabel || '');
            return;
        }
        button.disabled = true;
        try {
            if (notificationPermission() !== 'granted') {
                const permission = await enableNotifications();
                updateNotificationButton();
                if (permission !== 'granted') {
                    setPushStatus(permission === 'denied' ? (section.dataset.blockedLabel || '') : '');
                    return;
                }
            }
            const registration = await pushRegistration();
            if (!registration || !registration.pushManager) {
                setPushStatus(section.dataset.unsupportedLabel || '');
                return;
            }
            const keyResponse = await pushRequest('/api-keys/push/key');
            const keyData = await keyResponse.json().catch(() => ({}));
            if (!keyResponse.ok || !keyData.public_key) {
                throw new Error(keyData.error || 'key unavailable');
            }
            const subscription = await registration.pushManager.subscribe({
                userVisibleOnly: true,
                applicationServerKey: urlBase64ToUint8Array(keyData.public_key)
            });
            const response = await pushRequest('/api-keys/push/subscribe', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(subscription.toJSON())
            });
            if (!response.ok) {
                const data = await response.json().catch(() => ({}));
                throw new Error(data.error || 'subscribe failed');
            }
            setPushStatus(section.dataset.enabledLabel || '');
        } catch (e) {
            if (window.DEBUG_JS) console.warn('Background push enable failed:', e);
            setPushStatus(section.dataset.errorLabel || '');
        } finally {
            await updatePushButton();
        }
    }

    async function disableBackgroundPush() {
        const section = document.getElementById('push-section');
        if (!section) return;
        try {
            const subscription = await currentPushSubscription();
            if (subscription) {
                const endpoint = subscription.endpoint;
                if (typeof subscription.unsubscribe === 'function') await subscription.unsubscribe();
                await pushRequest('/api-keys/push/unsubscribe', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ endpoint: endpoint })
                }).catch(() => {});
            }
            setPushStatus(section.dataset.disabledLabel || '');
        } catch (e) {
            setPushStatus(section.dataset.errorLabel || '');
        }
        await updatePushButton();
    }

    function toggleBackgroundPush() {
        const button = document.getElementById('enable-push-button');
        if (!button) return;
        if (button.dataset.subscribed === 'true') disableBackgroundPush();
        else enableBackgroundPush();
    }

    document.addEventListener('DOMContentLoaded', function() {
        serviceWorkerPromise = registerServiceWorker();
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
        const pushButton = document.getElementById('enable-push-button');
        if (pushButton) {
            pushButton.addEventListener('click', toggleBackgroundPush);
            updatePushButton();
        }
    });
})();
