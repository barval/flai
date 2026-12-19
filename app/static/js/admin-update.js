// app/static/js/admin-update.js
// Explicit, admin-triggered update check. No background polling or telemetry.
(function() {
    function showUpdateBanner(data) {
        const banner = document.getElementById('update-banner');
        if (!banner) return;
        banner.hidden = false;
        banner.innerHTML = '';
        if (!data || data.error) {
            banner.className = 'update-banner update-error';
            banner.textContent = window.TRANSLATIONS.update_check_failed || 'Could not check for updates';
            return;
        }
        if (data.update_available) {
            banner.className = 'update-banner update-available';
            const text = (window.TRANSLATIONS.update_available || 'Update available: v{version}')
                .replace('{version}', data.latest || '');
            banner.appendChild(document.createTextNode(text + ' '));
            if (data.url && /^https?:\/\//.test(data.url)) {
                const link = document.createElement('a');
                link.href = data.url;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.textContent = window.TRANSLATIONS.update_release_link || 'Open release page';
                banner.appendChild(link);
            }
        } else {
            banner.className = 'update-banner update-current';
            banner.textContent = (window.TRANSLATIONS.up_to_date || 'You are running the latest version (v{version})')
                .replace('{version}', data.current || '');
        }
    }

    document.addEventListener('DOMContentLoaded', function() {
        const button = document.getElementById('check-updates-button');
        if (!button) return;
        button.addEventListener('click', function() {
            const banner = document.getElementById('update-banner');
            if (banner) {
                banner.hidden = false;
                banner.className = 'update-banner';
                banner.textContent = '…';
            }
            button.disabled = true;
            fetch('/admin/api/update-check', { credentials: 'same-origin' })
                .then(response => response.json())
                .then(showUpdateBanner)
                .catch(() => showUpdateBanner({ error: 'unavailable' }))
                .finally(() => { button.disabled = false; });
        });
    });
})();
