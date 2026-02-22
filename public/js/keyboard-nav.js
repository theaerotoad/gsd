import Managers from './managers.js';
import UIRenderer from './ui-renderer.js';

class KeyboardNav {
    constructor() {
        this.gKeyTimer = null;
        this.lastKeyTime = 0;
        this.waitingForSecondKey = false;
    }

    init() {
        document.addEventListener('keydown', (e) => this.handleKeyDown(e));
    }

    handleKeyDown(e) {
        // Ignore if typing in inputs
        const activeTag = document.activeElement.tagName;
        if (activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT') {
            return;
        }

        const now = Date.now();
        const char = e.key.toLowerCase();

        // Check for "g" key chord
        if (this.waitingForSecondKey) {
            // We are in the chord state
            if (now - this.lastKeyTime > 800) {
                // Timeout exceeded
                this.waitingForSecondKey = false;
            } else {
                // Process second key
                if (this.processGChord(char)) {
                    e.preventDefault();
                }
                this.waitingForSecondKey = false;
                return;
            }
        }

        if (char === 'g') {
            this.waitingForSecondKey = true;
            this.lastKeyTime = now;
            // Don't prevent default yet, allowing for typing if not trapped
        }
    }

    processGChord(key) {
        switch (key) {
            case 't':
                // Go to Today
                window.dispatchEvent(new CustomEvent('filter-changed', { detail: { type: 'today' } }));
                return true;
            case 'i':
                // Go to Inbox
                window.dispatchEvent(new CustomEvent('filter-changed', { detail: { type: 'inbox' } }));
                return true;
            case 's':
                // Open Settings
                if (window.app && window.app.openSettings) {
                    window.app.openSettings();
                }
                return true;
            case 'a':
                // Archive Visible
                UIRenderer.handleArchive();
                return true;
            case 'g':
                // Open Quick Nav Modal
                Managers.openQuickNav();
                return true;
        }
        return false;
    }
}

export default new KeyboardNav();