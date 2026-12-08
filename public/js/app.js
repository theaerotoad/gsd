import dbLocal from './db-local.js';
import syncEngine from './sync-engine.js';
import nlpProcessor from './nlp-processor.js';
import uiRenderer from './ui-renderer.js';
import taskEditor from './task-editor.js';
import Sidebar from './sidebar.js';
import Managers from './managers.js';
import QueryCompiler from './query-compiler.js';
import CONFIG from './config.js';
import backupSystem from './backup-system.js';
import keyboardNav from './keyboard-nav.js';
import voiceRecorder from './voice-recorder.js';

const App = {
    currentFilter: { type: 'inbox', id: null },
    
    // UI Touch State
    touchStartX: 0,
    touchStartY: 0,
    
    // Auto-Scroll State
    pendingScrollToId: null,

    // Sync Tracking
    lastSyncTime: null,
    lastUpdateTime: null,

    async init() {
        this.setupGlobalLogging(); 
        this.initTheme();
        this.bindTouchGestures(); 
        
        // Register PWA service worker (best-effort; never block app start)
        if ('serviceWorker' in navigator && location.protocol !== 'file:') {
            window.addEventListener('load', () => {
                navigator.serviceWorker.register('sw.js').catch(err => console.warn('SW registration failed:', err));
            });
        }

        if (!this.checkAuth()) return;
        await this.startSystem();
    },

    setupGlobalLogging() {
        const debugConsole = document.getElementById('touch-debug-content');
        const originalLog = console.log;
        const originalWarn = console.warn;
        const originalError = console.error;
        
        const writeToScreen = (type, args) => {
             const isDebugVisible = document.getElementById('touch-debug-console') && 
                                    !document.getElementById('touch-debug-console').classList.contains('hidden');
            if (isDebugVisible && debugConsole) {
                const line = document.createElement('div');
                if (type === 'error') line.className = 'text-red-400 font-bold break-words';
                else if (type === 'warn') line.className = 'text-yellow-400 break-words';
                else line.className = 'text-green-400 break-words';
                
                // Parse objects/errors nicely instead of [object Object]
                const parsedArgs = args.map(a => {
                    if (a instanceof Error) return a.message;
                    if (typeof a === 'object') return JSON.stringify(a);
                    return String(a);
                });
                
                line.textContent = `[${type.toUpperCase()}] ` + parsedArgs.join(' ');
                debugConsole.appendChild(line);
                debugConsole.scrollTop = debugConsole.scrollHeight; // Auto-scroll
            }
        };
        
        console.log = (...args) => { originalLog.apply(console, args); writeToScreen('log', args); };
        console.warn = (...args) => { originalWarn.apply(console, args); writeToScreen('warn', args); };
        console.error = (...args) => { originalError.apply(console, args); writeToScreen('error', args); };
    },

    checkAuth() {
        const userId = localStorage.getItem('user_id');
        const username = localStorage.getItem('username');
        if (!userId) {
            this.showLoginModal();
            return false;
        }
        this.updateUserBadge(username);
        QueryCompiler.setContext(userId);
        return true;
    },

    showLoginModal() {
        const modal = document.getElementById('login-modal');
        const form = document.getElementById('login-form');
        const input = document.getElementById('username-input');
        
        modal.classList.remove('hidden');
        input.focus();

        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            const username = input.value.trim();
            if(!username) return;

            try {
                const res = await fetch(CONFIG.API_LOGIN, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username })
                });
                if(!res.ok) throw new Error("Login failed");
                const data = await res.json();
                
                localStorage.setItem('user_id', data.user_id);
                localStorage.setItem('username', data.username);
                modal.classList.add('hidden');
                this.updateUserBadge(data.username);
                
                QueryCompiler.setContext(data.user_id); 
                await this.startSystem();

            } catch (err) { alert(err.message); }
        });
    },

    updateUserBadge(username) {
        const nameDisplay = document.getElementById('user-name-display');
        const avatar = document.getElementById('user-avatar-initial');
        const settingsName = document.getElementById('settings-username');
        
        if(nameDisplay) nameDisplay.textContent = username;
        if(avatar) avatar.textContent = username.charAt(0).toUpperCase();
        if(settingsName) settingsName.textContent = username;
    },

    setLoadingState(isLoading, message = "Loading Workspace...", submessage = "Synchronizing local data...") {
        const overlay = document.getElementById('hydration-overlay');
        if (!overlay) return;
        
        const progContainer = document.getElementById('hydration-progress-container');
        const progBar = document.getElementById('hydration-progress-bar');

        if (isLoading) {
            const h2 = overlay.querySelector('h2');
            if (h2) h2.textContent = message;
            const p = overlay.querySelector('p');
            if (p) p.textContent = submessage;
            if (progContainer) progContainer.classList.add('hidden');
            if (progBar) progBar.style.width = '0%';
            overlay.classList.remove('hidden');
        } else {
            overlay.classList.add('hidden');
            if (progContainer) progContainer.classList.add('hidden');
            if (progBar) progBar.style.width = '0%';
        }
    },

    async startSystem() {
        try {
            this.setLoadingState(true, "Loading Workspace...", "Synchronizing local data...");
            this.setupSyncStatusListeners();

            await dbLocal.init();
            this.updatePersistenceUI();
            await dbLocal.seedData();
            await syncEngine.init(); 

            await nlpProcessor.loadMetadata();
            taskEditor.init();
            Managers.init();
            keyboardNav.init();

            window.app = {
                db: dbLocal,
                sync: syncEngine,
                nlp: nlpProcessor,
                editor: taskEditor,
                currentFilter: this.currentFilter,
                toggleSearch: this.toggleSearch.bind(this),
                openSettings: this.openSettings.bind(this)
            };
            
            this.bindEvents();
            Sidebar.init();
            
            const taskInput = document.getElementById('task-input');
            if (taskInput) uiRenderer.setupAutocomplete(taskInput);

            await Sidebar.render();
            await this.refreshTasks();
            
            syncEngine.addEventListener('database-updated', async () => {
                 this.lastUpdateTime = new Date();
                 this.updateSyncTooltip();
                 this.triggerSyncFlash();
                 await Sidebar.render(); 
                 await nlpProcessor.refresh();
                 await this.refreshTasks();
            });

        } catch (err) {
            console.error("App init failed:", err);
            this.updateSyncUI('error');
        } finally {
            this.setLoadingState(false);
        }
    },

    toggleQuickAdd(show, autoMic = false) {
        const modal = document.getElementById('quick-add-modal');
        const input = document.getElementById('task-input');
        this.isAutoMic = autoMic;
        
        if (show) {
            modal.classList.remove('hidden');
            // iOS Safari ignores interactive-widget=resizes-content, so lift the
            // sheet above the keyboard manually via visualViewport.
            this.detachKeyboardTracking = this.trackKeyboard(modal);
            setTimeout(() => {
                // preventScroll: avoid the page jumping while the keyboard opens
                input.focus({ preventScroll: true });
                if (autoMic && !voiceRecorder.isListening) {
                    document.getElementById('btn-mic').click();
                }
            }, 50); 
        } else {
            if (this.detachKeyboardTracking) { this.detachKeyboardTracking(); this.detachKeyboardTracking = null; }
            modal.classList.add('hidden');
            uiRenderer.hideSuggestions();
            input.blur();
            if (voiceRecorder.isListening) {
                voiceRecorder.stop();
            }
        }
    },

    // Lifts the quick-add sheet above the on-screen keyboard on browsers that
    // don't resizes-content with interactive-widget (iOS Safari). On Android
    // Chrome the layout viewport already shrinks, so the overlap is ~0 and this
    // is a no-op. Returns a detach function.
    trackKeyboard(sheetEl) {
        const vv = window.visualViewport;
        if (!vv) return () => {};
        const apply = () => {
            const overlap = Math.max(0, (window.innerHeight || document.documentElement.clientHeight) - (vv.height + vv.offsetTop));
            if (overlap > 40) sheetEl.style.bottom = overlap + 'px';
            else sheetEl.style.bottom = '';
        };
        vv.addEventListener('resize', apply);
        vv.addEventListener('scroll', apply);
        apply();
        return () => {
            vv.removeEventListener('resize', apply);
            vv.removeEventListener('scroll', apply);
            sheetEl.style.bottom = '';
        };
    },

    showToast(message) {
        const toast = document.getElementById('toast-notification');
        const msgEl = document.getElementById('toast-message');
        if (!toast || !msgEl) return;

        msgEl.textContent = message;
        toast.classList.remove('opacity-0');
        toast.classList.add('opacity-100');

        if (this.toastTimer) clearTimeout(this.toastTimer);
        this.toastTimer = setTimeout(() => {
            toast.classList.remove('opacity-100');
            toast.classList.add('opacity-0');
        }, 3000);
    },

    toggleSearch(show) {
        const searchInput = document.getElementById('search-view-input');
        const title = document.getElementById('view-title');
        
        if (show) {
            title.classList.add('hidden');
            searchInput.classList.remove('hidden');
            searchInput.focus();
            searchInput.select();
        } else {
            searchInput.classList.add('hidden');
            title.classList.remove('hidden');
        }
    },

    openSettings() {
        document.getElementById('settings-modal').classList.remove('hidden');
    },

    toggleSidebar(show) {
        const sidebar = document.getElementById('sidebar');
        if (show) sidebar.classList.remove('-translate-x-full');
        else sidebar.classList.add('-translate-x-full');
    },

    bindTouchGestures() {
        const EDGE_THRESHOLD = 40; 
        const SWIPE_MIN = 100;    
        const ANGLE_MAX = 50;     

        document.addEventListener('touchstart', (e) => {
            this.touchStartX = e.touches[0].clientX;
            this.touchStartY = e.touches[0].clientY;
        }, { passive: true });

        document.addEventListener('touchend', (e) => {
            const touchEndX = e.changedTouches[0].clientX;
            const touchEndY = e.changedTouches[0].clientY;
            
            const dx = touchEndX - this.touchStartX;
            const dy = Math.abs(touchEndY - this.touchStartY);

            if (this.touchStartX <= EDGE_THRESHOLD && dx > SWIPE_MIN && dy < ANGLE_MAX) {
                this.toggleSidebar(true);
            }
            
            const sidebar = document.getElementById('sidebar');
            const isSidebarOpen = !sidebar.classList.contains('-translate-x-full');
            if (isSidebarOpen && dx < -SWIPE_MIN && dy < ANGLE_MAX) {
                this.toggleSidebar(false);
            }
        }, { passive: true });
    },

    bindEvents() {
        const hamburger = document.getElementById('hamburger-btn');
        const closeSidebarBtn = document.getElementById('sidebar-close-btn');

        if (hamburger) hamburger.onclick = () => {
            const sidebarEl = document.getElementById('sidebar');
            const isOpen = !sidebarEl.classList.contains('-translate-x-full');
            this.toggleSidebar(!isOpen);
        };
        if (closeSidebarBtn) closeSidebarBtn.onclick = () => this.toggleSidebar(false);

        // On mobile, tap anywhere outside the open sidebar to dismiss it
        document.addEventListener('click', (e) => {
            if (window.innerWidth >= 768) return;
            const sidebar = document.getElementById('sidebar');
            const searchInput = document.getElementById('search-view-input');
            const filterActive = searchInput && !searchInput.classList.contains('hidden');

            // Outside tap while filtering (Esc equivalent): dismiss, and swallow
            // the tap when it landed on a non-interactive area (blank space, row
            // text) so it doesn't fire the element underneath.
            if (filterActive) {
                if (e.target.closest('#search-view-input')) return; // taps in the field itself
                if (sidebar && !sidebar.classList.contains('-translate-x-full') && !sidebar.contains(e.target)) {
                    this.toggleSidebar(false);
                    return; // don't swallow taps outside the sidebar (FAB etc. still act)
                }
                const t = e.target;
                if (t.closest('button, a, input, select, textarea, [contenteditable="true"]') || t.isContentEditable || t.draggable) return;
                this.toggleSearch(false);
                e.stopPropagation();
                e.preventDefault();
            }

            if (!sidebar || sidebar.classList.contains('-translate-x-full')) return;
            if (sidebar.contains(e.target)) return;
            if (e.target.closest('#hamburger-btn')) return; // hamburger toggles on its own
            this.toggleSidebar(false);
        });

        // Mobile: a tap on the task list closes the open sidebar and is swallowed,
        // so it never opens the task underneath (capture phase, before row handlers).
        document.getElementById('task-list').addEventListener('click', (e) => {
            if (window.innerWidth >= 768) return;
            const sidebar = document.getElementById('sidebar');
            if (sidebar && !sidebar.classList.contains('-translate-x-full')) {
                this.toggleSidebar(false);
                e.stopPropagation();
                e.preventDefault();
            }
        }, true);

        const fab = document.getElementById('fab-add-task');
        if (fab) {
            let longPressTimer;
            let isLongPress = false;

            const startPress = (e) => {
                if (e.type === 'touchstart') e.preventDefault(); // Prevent duplicate touch events
                isLongPress = false;
                longPressTimer = setTimeout(() => {
                    isLongPress = true;
                    this.toggleQuickAdd(true, true);
                }, 500); // Trigger auto-mic long press after 500ms
            };

            const endPress = (e) => {
                clearTimeout(longPressTimer);
                if (!isLongPress && e.type !== 'mouseleave' && e.type !== 'touchcancel') {
                    this.toggleQuickAdd(true);
                }
                isLongPress = false;
            };

            fab.addEventListener('mousedown', startPress);
            fab.addEventListener('touchstart', startPress, { passive: false });
            fab.addEventListener('mouseup', endPress);
            fab.addEventListener('touchend', endPress);
            fab.addEventListener('mouseleave', endPress);
            fab.addEventListener('touchcancel', endPress);
        }

        const qaBackdrop = document.getElementById('quick-add-backdrop');
        if (qaBackdrop) qaBackdrop.onclick = () => this.toggleQuickAdd(false);

        const statusArea = document.getElementById('status-area');
        if (statusArea) {
            statusArea.onclick = () => {
                this.updateSyncUI('reconnecting');
                syncEngine.forceReconnect();
            };
        }

        document.addEventListener('keydown', (e) => {
            const activeTag = document.activeElement.tagName;
            const isInputActive = activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT';

            if (e.key === 'Escape') {
                if (!document.getElementById('search-view-input').classList.contains('hidden')) {
                    this.toggleSearch(false);
                    return;
                }
                if (this.isModalOpen()) {
                    this.toggleQuickAdd(false);
                    document.getElementById('edit-close-btn').click();
                    document.getElementById('project-close-btn').click();
                    document.getElementById('label-close-btn').click();
                    document.getElementById('filter-close-btn').click(); 
                    document.getElementById('settings-modal').classList.add('hidden');
                    Managers.closeQuickNav();
                    document.getElementById('confirmation-modal').classList.add('hidden');
                }
            }
            if (e.key === 'q' && !isInputActive) {
                if (this.isModalOpen()) return;
                e.preventDefault();
                this.toggleQuickAdd(true);
            }
            if (e.key === '/' && !isInputActive) {
                if (this.isModalOpen()) return;
                e.preventDefault();
                this.toggleSearch(true);
            }
        });

        const searchInput = document.getElementById('search-view-input');
        searchInput.addEventListener('keydown', async (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                const query = searchInput.value.trim();
                
                if (query) {
                    window.dispatchEvent(new CustomEvent('filter-changed', {
                        detail: { type: 'custom', raw: query }
                    }));
                } else {
                    window.dispatchEvent(new CustomEvent('filter-changed', { detail: { type: 'inbox' } }));
                }
                searchInput.blur();
                this.toggleSearch(false);
            }
        });

        window.addEventListener('filter-changed', (e) => {
            this.currentFilter = e.detail;
            if (window.app) window.app.currentFilter = this.currentFilter;
            this.updateTitle();
            this.refreshTasks();
            if(window.innerWidth < 768) this.toggleSidebar(false);
        });

        const form = document.getElementById('add-task-form');
        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            const input = document.getElementById('task-input');
            const rawText = input.value.trim();
            if (!rawText) return;
            
            const btn = document.getElementById('add-btn');
            btn.disabled = true;
            if (voiceRecorder.isListening) voiceRecorder.stop();

            try {
                const parsed = nlpProcessor.parse(rawText);
                let finalProjectId = parsed.project_id;
                
                if (!finalProjectId && !parsed.new_project_name && this.currentFilter.type === 'project') {
                    finalProjectId = this.currentFilter.id;
                }
                
                // Context (Label) View: Default to Current Label
                if (this.currentFilter.type === 'label') {
                    if (!parsed.label_ids.includes(this.currentFilter.id)) {
                        parsed.label_ids.push(this.currentFilter.id);
                    }
                }

                if (!finalProjectId && parsed.new_project_name) {
                    finalProjectId = await syncEngine.queueCommand('project_add', { name: parsed.new_project_name, color: 48 });
                }

                // Handle New Labels
                if (parsed.new_label_names && parsed.new_label_names.length > 0) {
                    for (const name of parsed.new_label_names) {
                        const newLabelId = await syncEngine.queueCommand('label_add', { 
                            name: name, 
                            color: 48 // Default color
                        });
                        parsed.label_ids.push(newLabelId);
                    }
                }

                // Fallback to Inbox
                if (!finalProjectId) {
                    finalProjectId = CONFIG.INBOX_PROJECT_ID;
                }

                // Today View: Default to Today
                if (!parsed.due && this.currentFilter.type === 'today') {
                    const d = new Date();
                    const localDate = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
                    parsed.due = { date: localDate, string: 'today', rrule: null };
                }

                const args = {
                    content: parsed.content,
                    project_id: finalProjectId,
                    label_ids: parsed.label_ids, 
                    priority: parsed.priority,
                    due_date: parsed.due ? parsed.due.date : null,
                    due_string: parsed.due ? parsed.due.string : null,
                    rrule: parsed.due ? parsed.due.rrule : null 
                };

                const newId = await syncEngine.queueCommand('item_add', args);
                
                // Set pending scroll for next refresh
                this.pendingScrollToId = newId;

                input.value = '';
                uiRenderer.hideSuggestions();
                this.toggleQuickAdd(false); 

            } catch (err) {
                console.error(err);
            } finally {
                btn.disabled = false;
            }
        });
        
        // --- User Profile & Settings Bindings ---
        const userTrigger = document.getElementById('user-profile-trigger');
        if (userTrigger) {
            userTrigger.onclick = () => document.getElementById('settings-modal').classList.remove('hidden');
        }

        document.getElementById('btn-signout').onclick = () => { localStorage.clear(); location.reload(); };
        
        document.getElementById('btn-export').onclick = () => backupSystem.exportBackup();
        document.getElementById('btn-export-report').onclick = () => {
            backupSystem.exportMarkdownReport();
            document.getElementById('settings-modal').classList.add('hidden');
        };
        
        const btnForceSync = document.getElementById('btn-force-sync');
        if (btnForceSync) {
            btnForceSync.onclick = () => {
                document.getElementById('settings-modal').classList.add('hidden');
                Managers.showConfirm("Rebuild local database from the server? Unsaved offline changes will be lost.", async () => {
                    this.setLoadingState(true, "Rebuilding Database...", "Please wait while we wipe and sync data...");
                    try {
                        await syncEngine.resetAndHydrate();
                        await Sidebar.render();
                        await nlpProcessor.refresh();
                        await this.refreshTasks();
                    } catch (e) {
                        console.error(e);
                    } finally {
                        this.setLoadingState(false);
                    }
                });
            };
        }
        
        const fileInput = document.getElementById('import-file-input');
        document.getElementById('btn-import').onclick = () => fileInput.click();
        fileInput.onchange = (e) => {
            if (e.target.files.length > 0) {
                backupSystem.importBackup(e.target.files[0]);
                e.target.value = ''; // Reset
            }
        };

        const debugToggle = document.getElementById('toggle-debug');
        if(debugToggle) {
             debugToggle.checked = localStorage.getItem('show_touch_debug') === 'true';
             debugToggle.onchange = (e) => {
                localStorage.setItem('show_touch_debug', e.target.checked);
                if(e.target.checked) document.getElementById('touch-debug-console').classList.remove('hidden');
                else document.getElementById('touch-debug-console').classList.add('hidden');
             };
        }

        const autoAddToggle = document.getElementById('toggle-auto-add');
        if (autoAddToggle) {
            const storedVal = localStorage.getItem('auto_add_voice');
            autoAddToggle.checked = storedVal !== 'false'; // Default to true
            autoAddToggle.onchange = (e) => {
                localStorage.setItem('auto_add_voice', e.target.checked);
            };
        }

        const whisperEndpointInput = document.getElementById('whisper-endpoint-input');
        if(whisperEndpointInput) {
            whisperEndpointInput.value = localStorage.getItem('whisper_endpoint') || '';
            whisperEndpointInput.addEventListener('change', (e) => {
                localStorage.setItem('whisper_endpoint', e.target.value.trim());
            });
        }

        const whisperModelInput = document.getElementById('whisper-model-input');
        if(whisperModelInput) {
            whisperModelInput.value = localStorage.getItem('whisper_model') || '';
            whisperModelInput.addEventListener('change', (e) => {
                localStorage.setItem('whisper_model', e.target.value.trim());
            });
        }

        const btnMic = document.getElementById('btn-mic');
        if (btnMic) {
            btnMic.onclick = async () => {
                if (voiceRecorder.isListening) {
                    await voiceRecorder.stopAndProcess();
                } else {
                    await voiceRecorder.start(async (text) => {
                        const taskInput = document.getElementById('task-input');
                        if (taskInput) {
                            let processedText = text;
                            
                            // Infer Projects
                            const projects = await dbLocal.query("SELECT name FROM projects WHERE is_deleted=0");
                            projects.forEach(p => {
                                const regex = new RegExp(`\\b(${p.name})\\b`, 'gi');
                                processedText = processedText.replace(regex, `#${p.name}`);
                            });

                            // Infer Contexts (Labels)
                            const labels = await dbLocal.query("SELECT name FROM labels WHERE is_deleted=0");
                            labels.forEach(l => {
                                const regex = new RegExp(`\\b(${l.name})\\b`, 'gi');
                                processedText = processedText.replace(regex, `@${l.name}`);
                            });

                            const val = taskInput.value.trim();
                            taskInput.value = val ? `${val} ${processedText}` : processedText;
                            taskInput.focus();
                            
                            const shouldAutoAdd = localStorage.getItem('auto_add_voice') !== 'false';
                            if (this.isAutoMic && shouldAutoAdd) {
                                document.getElementById('add-btn').click();
                                this.showToast(processedText);
                            }
                        }
                    });
                }
            };
        }
    },

    setupSyncStatusListeners() {
        dbLocal.addEventListener('initializing', () => this.updateSyncUI('initializing'));
        syncEngine.addEventListener('hydrating', () => this.updateSyncUI('hydrating'));
        
        syncEngine.addEventListener('sync-progress', (e) => {
            const { current, total, phase, message } = e.detail;
            const overlay = document.getElementById('hydration-overlay');
            if (overlay && !overlay.classList.contains('hidden')) {
                const p = overlay.querySelector('p');
                const progContainer = document.getElementById('hydration-progress-container');
                const progBar = document.getElementById('hydration-progress-bar');

                if (phase === 'fetching') {
                    if (p) p.textContent = message;
                    if (progContainer) progContainer.classList.add('hidden');
                } else if (total > 0) {
                    const percent = Math.round((current / total) * 100);
                    if (p) p.textContent = `Applying changes: ${current} of ${total} (${percent}%)`;
                    if (progContainer && progBar) {
                        progContainer.classList.remove('hidden');
                        progBar.style.width = `${percent}%`;
                    }
                }
            }
        });

        syncEngine.addEventListener('status-change', (e) => {
            if (e.detail.status === 'desync') this.isDesynced = true;
            else if (['sse-connected', 'online', 'syncing'].includes(e.detail.status)) {
                this.lastSyncTime = new Date();
                // Explicitly NOT clearing isDesynced here, so the warning persists until a rebuild
            }
            this.updateSyncTooltip();
            this.updateSyncUI(e.detail.status);
        });
        syncEngine.addEventListener('sync-success', () => {
            this.lastSyncTime = new Date();
            this.isDesynced = false; // Only clear on a 100% successful parity check
            this.updateSyncTooltip();
            this.triggerSyncFlash();
            this.updateSyncUI('sse-connected');
        });
    },

    triggerSyncFlash() {
        const dot = document.getElementById('connection-status');
        if (!dot) return;
        
        // Add a temporary subtle glowing effect
        dot.classList.add('ring-4', 'ring-green-400', 'ring-opacity-50', 'scale-150');
        
        if (this.syncFlashTimer) clearTimeout(this.syncFlashTimer);
        this.syncFlashTimer = setTimeout(() => {
            dot.classList.remove('ring-4', 'ring-green-400', 'ring-opacity-50', 'scale-150');
        }, 400);
    },

    updateSyncTooltip() {
        const area = document.getElementById('status-area');
        if (!area) return;
        const formatTime = (d) => d ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : 'Never';
        
        if (this.isDesynced) {
            area.title = `⚠️ DESYNC DETECTED\nServer and local item counts do not match.\nPlease go to Settings > Force Full Rebuild.`;
        } else {
            area.title = `Last Connected: ${formatTime(this.lastSyncTime)}\nLast Data Change: ${formatTime(this.lastUpdateTime)}\n\n(Tap to force reconnect)`;
        }
    },

    updateSyncUI(status) {
        const dot = document.getElementById('connection-status');
        
        if(!dot) return;

        // Preserve ring/scale classes if an animation is actively running
        const isFlashing = dot.classList.contains('scale-150');

        dot.className = "w-2.5 h-2.5 rounded-full transition-all duration-300";
        if (isFlashing) dot.classList.add('ring-4', 'ring-green-400', 'ring-opacity-50', 'scale-150');

        // Hard lock the red indicator if we are in a desync state
        if (this.isDesynced) {
            dot.classList.add('bg-red-500', 'animate-pulse');
            return;
        }

        switch (status) {
            case 'initializing': dot.classList.add('bg-gray-400'); break;
            case 'hydrating':
            case 'syncing': dot.classList.add('bg-green-500', 'animate-pulse'); break;
            case 'sse-connected':
            case 'online': dot.classList.add('bg-green-500'); break;
            case 'reconnecting': dot.classList.add('bg-yellow-400', 'animate-pulse'); break;
            case 'error':
            case 'offline':
            default: dot.classList.add('bg-gray-300', 'dark:bg-gray-600'); break;
        }
    },

    updatePersistenceUI() {
        const el = document.getElementById('storage-indicator');
        if(!el) return;
        el.classList.remove('hidden');
        if (dbLocal.isEphemeral) {
            el.innerHTML = '<i class="ri-alert-line"></i>';
            el.className = "text-red-500 text-lg leading-none animate-pulse";
            el.title = "Warning: Memory Only. Data lost on refresh.";
        } else {
            el.innerHTML = '<i class="ri-save-3-line"></i>'; 
            el.className = "text-gray-400 dark:text-gray-600 text-lg leading-none";
            el.title = "Data saved to device";
        }
    },

    isModalOpen() {
        return !document.getElementById('edit-modal').classList.contains('hidden') ||
               !document.getElementById('project-modal').classList.contains('hidden') ||
               !document.getElementById('label-modal').classList.contains('hidden') ||
               !document.getElementById('filter-modal').classList.contains('hidden') ||
               !document.getElementById('settings-modal').classList.contains('hidden') ||
               !document.getElementById('login-modal').classList.contains('hidden') ||
               !document.getElementById('quick-add-modal').classList.contains('hidden') ||
               !document.getElementById('quick-nav-modal').classList.contains('hidden') ||
               !document.getElementById('confirmation-modal').classList.contains('hidden');
    },

    initTheme() {
        const setTheme = (isDark) => {
            if (isDark) {
                document.documentElement.classList.add('dark');
                localStorage.theme = 'dark';
            } else {
                document.documentElement.classList.remove('dark');
                localStorage.theme = 'light';
            }
        };
        if (localStorage.theme === 'dark' || (!('theme' in localStorage) && window.matchMedia('(prefers-color-scheme: dark)').matches)) {
            setTheme(true);
        }
        const toggleBtn = document.getElementById('theme-toggle');
        if (toggleBtn) {
            toggleBtn.onclick = () => {
                const isCurrentlyDark = document.documentElement.classList.contains('dark');
                setTheme(!isCurrentlyDark);
            };
        }
    },

    updateTitle() {
        const title = document.getElementById('view-title');
        const f = this.currentFilter;
        if(f.type === 'inbox') title.textContent = "Inbox";
        else if(f.type === 'today') title.textContent = "Today";
        else if(f.type === 'project') {
            dbLocal.queryOne("SELECT name FROM projects WHERE id=?", [f.id]).then(r => {
                if(r) title.textContent = r.name;
            });
        } else if(f.type === 'label') {
            dbLocal.queryOne("SELECT name FROM labels WHERE id=?", [f.id]).then(r => {
                if(r) title.textContent = "@" + r.name;
            });
        } else if(f.type === 'saved_filter') {
            dbLocal.queryOne("SELECT name FROM saved_filters WHERE id=?", [f.id]).then(r => {
                if(r) title.textContent = r.name;
            });
        } else if(f.type === 'custom') {
            title.textContent = f.raw || "Filter";
        }
    },

    async refreshTasks() {
        const f = this.currentFilter;
        
        if (f.type === 'custom' && f.raw && f.raw.includes(',')) {
            const subQueries = f.raw.split(',').map(s => s.trim()).filter(s => s);
            const results = [];

            for (const qStr of subQueries) {
                const compiled = QueryCompiler.compile(qStr);
                if (compiled.fallbackTextSearch) {
                    this._warnQueryFallback(qStr);
                }
                const sql = this._buildSql(compiled.sql, compiled.orderBy);
                const tasks = await dbLocal.query(sql, compiled.params);
                results.push({
                    title: qStr,
                    tasks: tasks
                });
            }
            uiRenderer.renderMultiList(results);
            return;
        }

        let whereClause = "1=1";
        let params = [];
        let projectHierarchy = null;
        let orderByClause = null;

        if (f.type === 'inbox') {
            whereClause = `i.project_id = ?`;
            params.push(CONFIG.INBOX_PROJECT_ID);
        } else if (f.type === 'today') {
            const d = new Date();
            const todayStr = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
            whereClause = `i.due_date LIKE ?`;
            params.push(`${todayStr}%`);
        } else if (f.type === 'project') {
            const p = await dbLocal.queryOne("SELECT id, name FROM projects WHERE id = ?", [f.id]);
            if (p) {
                projectHierarchy = [p]; 
                whereClause = `i.project_id = ?`;
                params.push(f.id);
            } else {
                whereClause = "0=1"; 
            }
        } else if (f.type === 'label') {
            whereClause = `i.id IN (SELECT item_id FROM item_labels WHERE label_id = ?)`;
            params.push(f.id);
        } else if (f.type === 'custom') {
            const compiled = QueryCompiler.compile(f.raw);
            if (compiled.fallbackTextSearch) {
                this._warnQueryFallback(f.raw);
            }
            whereClause = compiled.sql;
            params = compiled.params;
            orderByClause = compiled.orderBy;
        } else if (f.type === 'saved_filter') {
            const filter = await dbLocal.queryOne("SELECT query FROM saved_filters WHERE id=?", [f.id]);
            if(filter) {
                const compiled = QueryCompiler.compile(filter.query);
                if (compiled.fallbackTextSearch) {
                    this._warnQueryFallback(filter.query);
                }
                whereClause = compiled.sql;
                params = compiled.params;
                orderByClause = compiled.orderBy;
            } else {
                whereClause = "0=1"; 
            }
        }

        const fullSql = this._buildSql(whereClause, orderByClause);
        const tasks = await dbLocal.query(fullSql, params);
        
        uiRenderer.renderList(tasks, projectHierarchy, this.pendingScrollToId);
        this.pendingScrollToId = null; // Reset after render
    },

    _warnQueryFallback(queryStr) {
        // The query compiler could not parse the filter and degraded to a
        // plain content text search; make that visible instead of silent.
        const msg = `Could not parse filter "${queryStr}"; searched task text instead.`;
        try {
            this.showToast(msg);
        } catch (e) {}
        if (typeof console !== 'undefined') {
            console.warn('Query fallback to text search:', msg);
        }
    },

    _buildSql(whereClause, orderBy) {
        // Default sort: Order by manual order and priority. 
        // We removed 'i.checked ASC' so completed tasks don't jump to the bottom.
        const sort = orderBy || `COALESCE(i.child_order, 0) ASC, COALESCE(i.priority, 4) ASC, i.id ASC`;
        
        return `
            SELECT i.*, p.name as project_name, p.color as project_color, GROUP_CONCAT(l.id || ':::' || l.name || ':::' || COALESCE(l.color, 48)) as label_info
            FROM items i
            LEFT JOIN projects p ON i.project_id = p.id
            LEFT JOIN item_labels il ON i.id = il.item_id
            LEFT JOIN labels l ON il.label_id = l.id
            WHERE 
                i.is_deleted = 0 
                AND i.is_archived = 0
                AND ${whereClause}
            GROUP BY i.id 
            ORDER BY ${sort}
        `;
    }
};

document.addEventListener('DOMContentLoaded', () => App.init());

// Build marker: check `window.appVersion` in the console to confirm which
// copy of app.js the page actually loaded (diagnoses stale SW cache).
window.appVersion = '2024-07-gsd-v11';
