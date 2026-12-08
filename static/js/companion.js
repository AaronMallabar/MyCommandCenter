(function () {
    "use strict";

    let compState = null;
    let popoverOpen = false;
    let popoverTab = "status"; // "status" | "chat" | "customize"
    let bubbleDismissed = false;
    let nudgeIndex = 0;
    let petIndex = 0;
    let trickIndex = 0;
    let customPetQuip = null;
    let refreshingAi = false;
    let chatSending = false;
    let prevDoneToday = null;

    // Preview state in Customize tab
    let previewPersonality = null;

    // 3D WebGL controller
    let controller3d = null;
    let init3dStarted = false;
    let webglFailed = false;

    // Roaming & physics state
    const POS_STORAGE_KEY = "companion_pos_x_v1";
    const CHAT_STORAGE_KEY = "companion_chat_history_v1";
    const PREFERS_REDUCED_MOTION = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

    function getStageWidth() {
        return window.innerWidth <= 768 ? 90 : 104;
    }

    let stageX = (() => {
        try {
            const raw = sessionStorage.getItem(POS_STORAGE_KEY);
            if (raw !== null) {
                const parsed = Number(raw);
                if (Number.isFinite(parsed)) return parsed;
            }
        } catch (_) {}
        return 18;
    })();
    let stageY = 0; // height above floor in px (positive = up)
    let velY = 0;
    let roamTargetX = stageX;
    let roamPhase = "idle"; // "idle" | "walk"
    let roamPhaseTimer = 4.2;
    let walkDir = 1;
    let walkSpeed = 56;
    let footstepTimer = 0;
    let isHovered = false;
    let isDragging = false;
    let pointerDown = false;
    let dragMoved = false;
    let suppressNextClick = false;
    let dragStartClientX = 0;
    let dragStartClientY = 0;
    let dragStartStageX = 0;
    let dragStartStageY = 0;
    let pointerLookX = 0;
    let pointerLookY = 0;
    let lastPhysTs = performance.now();

    let chatHistory = (() => {
        try {
            const raw = sessionStorage.getItem(CHAT_STORAGE_KEY);
            const parsed = raw ? JSON.parse(raw) : [];
            return Array.isArray(parsed) ? parsed : [];
        } catch (_) {
            return [];
        }
    })();

    function saveChatHistory() {
        try {
            sessionStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(chatHistory.slice(-16)));
        } catch (_) {}
    }

    function savePosX() {
        try {
            sessionStorage.setItem(POS_STORAGE_KEY, String(Math.round(stageX)));
        } catch (_) {}
    }

    const ANIMAL_META = {
        penguin: { emoji: "🐧", label: "Penguin" },
        fox: { emoji: "🦊", label: "Fox" },
        cat: { emoji: "🐱", label: "Cat" },
        shiba: { emoji: "🐶", label: "Shiba" },
        frog: { emoji: "🐸", label: "Frog" },
        robot: { emoji: "🤖", label: "Robo-Bot" },
    };

    const PERSONALITY_META = {
        coach: {
            emoji: "🏋️",
            badge: "Coach",
            label: "Motivating Coach",
            desc: "Grounded, steady, practical encouragement. Real next plays without cheesy hype or harshness.",
            sample: "Strong effort today. Lock in 30g protein and knock out one key task before wrapping up.",
            tricks: ["jumping_jacks", "backflip", "spin"],
            starters: ["What's my best next play?", "How's my recovery & fuel?", "Game plan for tonight?", "What context do you have?"],
        },
        scientist: {
            emoji: "🧪",
            badge: "Scientist",
            label: "Data Scientist",
            desc: "Quantified-self n=1 analyst. Cites exact ratios, calorie deltas, HRV, and highest-ROI interventions.",
            sample: "Deficit is -480 kcal (-20 vs target), protein density 42g/1k kcal. +16 oz water raises adherence.",
            tricks: ["scan", "spin", "backflip"],
            starters: ["Run my daily telemetry", "How's my deficit & protein?", "What's the highest-ROI move?", "Summarize my readiness data"],
        },
        strategist: {
            emoji: "🧭",
            badge: "Co-Pilot",
            label: "Tactical Co-Pilot",
            desc: "Zen composure + Coach utility + Scientist triage. Spots the single highest-leverage bottleneck fast.",
            sample: "Primary bottleneck: overdue house task. Clear that 15-min block now, then coast into evening.",
            tricks: ["scan", "backflip", "zen_float"],
            starters: ["What's my #1 bottleneck?", "Triage my remaining tasks", "Balance fuel & energy today", "What context do you have?"],
        },
        witty: {
            emoji: "✨",
            badge: "Witty",
            label: "Witty Sidekick",
            desc: "Clever, warm dry humor — the sweet spot between Cheerleader and Sarcastic. Zero guilt, real help.",
            sample: "7,800 steps and an actual workout? Your Garmin is bragging to the other watches.",
            tricks: ["spin", "backflip", "pet"],
            starters: ["Roast my day gently", "How's my deficit looking?", "Give me an easy win", "Am I recovered enough?"],
        },
        cheerleader: {
            emoji: "🌟",
            badge: "Hype",
            label: "Hype Cheerleader",
            desc: "Upbeat, warm, celebratory energy anchored to your real wins and daily progress.",
            sample: "You crushed that workout and hit your habits — unstoppable momentum today!",
            tricks: ["backflip", "spin", "jumping_jacks"],
            starters: ["Hype up my wins today!", "How's my deficit?", "What should I do next?", "Am I recovered?"],
        },
        sarcastic: {
            emoji: "😎",
            badge: "Dry Wit",
            label: "Dry Wit (Light)",
            desc: "Playful deadpan banter that stays affectionate and constructive — never harsh or guilt-tripping.",
            sample: "Hydration is at 40%. Bold strategy, maybe introduce yourself to a glass of water.",
            tricks: ["spin", "pet", "backflip"],
            starters: ["Give me the blunt truth", "How's my deficit?", "What am I procrastinating on?", "What context do you have?"],
        },
        zen: {
            emoji: "🪷",
            badge: "Zen",
            label: "Mindful Guide",
            desc: "Calm, low-stress rhythm grounded in your real numbers and one clear, practical micro-step.",
            sample: "Steady day: 4/6 tasks done, 420 kcal deficit. Take 10 quiet minutes for one open item.",
            tricks: ["zen_float", "spin", "pet"],
            starters: ["Calm check-in on my day", "One mindful next step?", "How's my energy & sleep?", "How's my calorie balance?"],
        },
    };

    const MOOD_PARTICLES = {
        celebrating: "✨",
        sad: "💧",
        overwhelmed: "💦",
        overeaten: "🍽️",
        hungry: "🍎",
        tired: "💤",
        happy: "",
    };

    function escapeHtml(str) {
        if (str === null || str === undefined) return "";
        return String(str)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function getMinX() {
        return 12;
    }

    function getMaxX() {
        return Math.max(24, window.innerWidth - getStageWidth() - 12);
    }

    function clampStageX(x) {
        return Math.max(getMinX(), Math.min(getMaxX(), x));
    }

    function renderFaceOverlay(mood, mouthY = 58) {
        if (mood === "celebrating") {
            return `
                <g class="comp-eyes">
                    <path d="M35 46 Q39 41 43 46" fill="none" stroke="#0f172a" stroke-width="2.6" stroke-linecap="round"/>
                    <path d="M57 46 Q61 41 65 46" fill="none" stroke="#0f172a" stroke-width="2.6" stroke-linecap="round"/>
                </g>
                <circle cx="33" cy="53" r="4" fill="#fb7185" opacity="0.55"/>
                <circle cx="67" cy="53" r="4" fill="#fb7185" opacity="0.55"/>
                <path d="M44 ${mouthY} Q50 ${mouthY + 8} 56 ${mouthY}" fill="#fb7185" stroke="#0f172a" stroke-width="2" stroke-linecap="round"/>
            `;
        }
        if (mood === "tired") {
            return `
                <g class="comp-eyes">
                    <path d="M35 46 Q39 49 43 46" fill="none" stroke="#0f172a" stroke-width="2.4" stroke-linecap="round"/>
                    <path d="M57 46 Q61 49 65 46" fill="none" stroke="#0f172a" stroke-width="2.4" stroke-linecap="round"/>
                </g>
                <circle cx="50" cy="${mouthY + 2}" r="2.6" fill="#0f172a" opacity="0.75"/>
            `;
        }
        if (mood === "sad") {
            return `
                <line x1="34" y1="39" x2="43" y2="42" stroke="#0f172a" stroke-width="2.2" stroke-linecap="round"/>
                <line x1="66" y1="39" x2="57" y2="42" stroke="#0f172a" stroke-width="2.2" stroke-linecap="round"/>
                <g class="comp-eyes">
                    <circle cx="39" cy="46" r="3.4" fill="#0f172a"/>
                    <circle cx="61" cy="46" r="3.4" fill="#0f172a"/>
                    <circle cx="38" cy="45" r="1.2" fill="#fff"/>
                    <circle cx="60" cy="45" r="1.2" fill="#fff"/>
                </g>
                <path d="M44 ${mouthY + 5} Q50 ${mouthY} 56 ${mouthY + 5}" fill="none" stroke="#0f172a" stroke-width="2.3" stroke-linecap="round"/>
            `;
        }
        if (mood === "overwhelmed") {
            return `
                <g class="comp-eyes">
                    <circle cx="39" cy="46" r="4.2" fill="#fff" stroke="#0f172a" stroke-width="1.8"/>
                    <circle cx="61" cy="46" r="4.2" fill="#fff" stroke="#0f172a" stroke-width="1.8"/>
                    <circle cx="39" cy="46" r="1.8" fill="#0f172a"/>
                    <circle cx="61" cy="46" r="1.8" fill="#0f172a"/>
                </g>
                <path d="M43 ${mouthY + 2} Q46 ${mouthY - 2} 50 ${mouthY + 2} Q54 ${mouthY + 6} 57 ${mouthY + 2}" fill="none" stroke="#0f172a" stroke-width="2.2" stroke-linecap="round"/>
            `;
        }
        if (mood === "overeaten") {
            return `
                <g class="comp-eyes">
                    <path d="M35 46 Q39 43 43 46" fill="none" stroke="#0f172a" stroke-width="2.5" stroke-linecap="round"/>
                    <path d="M57 46 Q61 43 65 46" fill="none" stroke="#0f172a" stroke-width="2.5" stroke-linecap="round"/>
                </g>
                <circle cx="32" cy="53" r="4.5" fill="#fb7185" opacity="0.6"/>
                <circle cx="68" cy="53" r="4.5" fill="#fb7185" opacity="0.6"/>
                <path d="M45 ${mouthY + 1} Q50 ${mouthY + 5} 55 ${mouthY + 1}" fill="none" stroke="#0f172a" stroke-width="2.2" stroke-linecap="round"/>
            `;
        }
        if (mood === "hungry") {
            return `
                <g class="comp-eyes">
                    <circle cx="39" cy="46" r="3.6" fill="#0f172a"/>
                    <circle cx="61" cy="46" r="3.6" fill="#0f172a"/>
                    <circle cx="38" cy="44.8" r="1.4" fill="#fff"/>
                    <circle cx="60" cy="44.8" r="1.4" fill="#fff"/>
                </g>
                <ellipse cx="50" cy="${mouthY + 2}" rx="3.4" ry="2.6" fill="#0f172a" opacity="0.8"/>
            `;
        }
        return `
            <g class="comp-eyes">
                <circle cx="39" cy="46" r="3.6" fill="#0f172a"/>
                <circle cx="61" cy="46" r="3.6" fill="#0f172a"/>
                <circle cx="37.8" cy="44.7" r="1.3" fill="#fff"/>
                <circle cx="59.8" cy="44.7" r="1.3" fill="#fff"/>
            </g>
            <circle cx="32" cy="52" r="3.5" fill="#fb7185" opacity="0.45"/>
            <circle cx="68" cy="52" r="3.5" fill="#fb7185" opacity="0.45"/>
            <path d="M44 ${mouthY} Q50 ${mouthY + 6} 56 ${mouthY}" fill="none" stroke="#0f172a" stroke-width="2.3" stroke-linecap="round"/>
        `;
    }

    function renderAnimalSvg(animal, mood) {
        const isChonk = mood === "overeaten";
        const bodyRx = isChonk ? 34 : 30;

        if (animal === "robot") {
            return `
                <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                    <line x1="50" y1="22" x2="50" y2="11" stroke="#64748b" stroke-width="3.5" stroke-linecap="round"/>
                    <circle cx="50" cy="9" r="4.5" fill="#38bdf8"/>
                    <rect class="comp-limb-l" x="15" y="54" width="10" height="22" rx="5" fill="#64748b"/>
                    <rect class="comp-limb-r" x="75" y="54" width="10" height="22" rx="5" fill="#64748b"/>
                    <rect x="27" y="54" width="46" height="33" rx="10" fill="#cbd5e1"/>
                    <rect x="37" y="61" width="26" height="17" rx="5" fill="#334155"/>
                    <circle cx="50" cy="69.5" r="4.5" fill="#38bdf8"/>
                    <rect x="24" y="21" width="52" height="36" rx="11" fill="#e2e8f0"/>
                    <rect x="30" y="28" width="40" height="22" rx="6" fill="#0f172a"/>
                    <g class="comp-eyes">
                        <circle cx="41" cy="38" r="3.8" fill="#38bdf8"/>
                        <circle cx="59" cy="38" r="3.8" fill="#38bdf8"/>
                    </g>
                    <path d="M43 45 Q50 ${mood === "sad" ? 42 : 49} 57 45" fill="none" stroke="#38bdf8" stroke-width="2.2" stroke-linecap="round"/>
                </svg>
            `;
        }

        if (animal === "fox") {
            return `
                <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                    <g class="comp-tail">
                        <path d="M72 72 Q92 60 86 44 Q78 52 70 62 Z" fill="#ea580c"/>
                        <path d="M86 44 Q90 48 87 53 Q82 49 86 44 Z" fill="#fff7ed"/>
                    </g>
                    <g class="comp-limb-l">
                        <polygon points="24,40 28,14 44,30" fill="#ea580c"/>
                        <polygon points="27,36 30,20 40,30" fill="#fed7aa"/>
                    </g>
                    <g class="comp-limb-r">
                        <polygon points="76,40 72,14 56,30" fill="#ea580c"/>
                        <polygon points="73,36 70,20 60,30" fill="#fed7aa"/>
                    </g>
                    <ellipse cx="50" cy="68" rx="${bodyRx - 2}" ry="22" fill="#f97316"/>
                    <ellipse cx="50" cy="72" rx="14" ry="15" fill="#fff7ed"/>
                    <ellipse cx="50" cy="49" rx="28" ry="23" fill="#f97316"/>
                    <path d="M23 51 Q35 66 50 66 Q65 66 77 51 Q66 70 50 70 Q34 70 23 51 Z" fill="#fff7ed"/>
                    ${renderFaceOverlay(mood, 56)}
                    <ellipse cx="50" cy="53" rx="3.4" ry="2.4" fill="#0f172a"/>
                </svg>
            `;
        }

        if (animal === "cat") {
            return `
                <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                    <path class="comp-tail" d="M74 74 Q92 66 86 48" fill="none" stroke="#64748b" stroke-width="6" stroke-linecap="round"/>
                    <g class="comp-limb-l">
                        <polygon points="25,40 27,15 44,29" fill="#64748b"/>
                        <polygon points="28,36 29,21 40,29" fill="#fda4af"/>
                    </g>
                    <g class="comp-limb-r">
                        <polygon points="75,40 73,15 56,29" fill="#64748b"/>
                        <polygon points="72,36 71,21 60,29" fill="#fda4af"/>
                    </g>
                    <ellipse cx="50" cy="69" rx="${bodyRx - 2}" ry="21" fill="#64748b"/>
                    <ellipse cx="50" cy="73" rx="14" ry="14" fill="#e2e8f0"/>
                    <ellipse cx="50" cy="50" rx="28" ry="23" fill="#94a3b8"/>
                    <line x1="20" y1="50" x2="31" y2="52" stroke="#1e293b" stroke-width="1.6" stroke-linecap="round"/>
                    <line x1="20" y1="55" x2="31" y2="55" stroke="#1e293b" stroke-width="1.6" stroke-linecap="round"/>
                    <line x1="80" y1="50" x2="69" y2="52" stroke="#1e293b" stroke-width="1.6" stroke-linecap="round"/>
                    <line x1="80" y1="55" x2="69" y2="55" stroke="#1e293b" stroke-width="1.6" stroke-linecap="round"/>
                    ${renderFaceOverlay(mood, 57)}
                    <polygon points="47,52 53,52 50,55" fill="#fda4af"/>
                </svg>
            `;
        }

        if (animal === "shiba") {
            return `
                <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                    <path class="comp-tail" d="M74 70 Q90 54 78 44" fill="none" stroke="#d97706" stroke-width="7" stroke-linecap="round"/>
                    <g class="comp-limb-l">
                        <polygon points="24,40 24,14 43,29" fill="#d97706"/>
                        <polygon points="27,36 28,20 39,29" fill="#fde68a"/>
                    </g>
                    <g class="comp-limb-r">
                        <polygon points="76,40 76,14 57,29" fill="#d97706"/>
                        <polygon points="73,36 72,20 61,29" fill="#fde68a"/>
                    </g>
                    <ellipse cx="50" cy="69" rx="${bodyRx - 2}" ry="21" fill="#f59e0b"/>
                    <ellipse cx="50" cy="73" rx="15" ry="15" fill="#fef3c7"/>
                    <ellipse cx="50" cy="50" rx="28" ry="23" fill="#f59e0b"/>
                    <ellipse cx="50" cy="57" rx="22" ry="15" fill="#fef3c7"/>
                    <circle cx="39" cy="39" r="2.6" fill="#fef3c7"/>
                    <circle cx="61" cy="39" r="2.6" fill="#fef3c7"/>
                    ${renderFaceOverlay(mood, 58)}
                    <ellipse cx="50" cy="53" rx="3.6" ry="2.5" fill="#0f172a"/>
                </svg>
            `;
        }

        if (animal === "frog") {
            return `
                <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                    <circle cx="34" cy="32" r="11" fill="#22c55e"/>
                    <circle cx="66" cy="32" r="11" fill="#22c55e"/>
                    <ellipse class="comp-limb-l" cx="24" cy="72" rx="7" ry="11" transform="rotate(20 24 72)" fill="#22c55e"/>
                    <ellipse class="comp-limb-r" cx="76" cy="72" rx="7" ry="11" transform="rotate(-20 76 72)" fill="#22c55e"/>
                    <ellipse cx="50" cy="68" rx="${bodyRx}" ry="22" fill="#22c55e"/>
                    <ellipse cx="50" cy="72" rx="18" ry="15" fill="#bbf7d0"/>
                    <ellipse cx="50" cy="50" rx="30" ry="21" fill="#4ade80"/>
                    <g class="comp-eyes">
                        <circle cx="34" cy="33" r="6.5" fill="#fff"/>
                        <circle cx="66" cy="33" r="6.5" fill="#fff"/>
                        <circle cx="34" cy="33" r="3" fill="#0f172a"/>
                        <circle cx="66" cy="33" r="3" fill="#0f172a"/>
                    </g>
                    <circle cx="31" cy="53" r="4" fill="#fb7185" opacity="0.5"/>
                    <circle cx="69" cy="53" r="4" fill="#fb7185" opacity="0.5"/>
                    <path d="M38 ${mood === "sad" ? 60 : 56} Q50 ${mood === "sad" ? 53 : 64} 62 ${mood === "sad" ? 60 : 56}" fill="none" stroke="#052e16" stroke-width="2.5" stroke-linecap="round"/>
                </svg>
            `;
        }

        return `
            <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                <ellipse class="comp-limb-l" cx="22" cy="60" rx="7" ry="16" transform="rotate(18 22 60)" fill="#1e293b"/>
                <ellipse class="comp-limb-r" cx="78" cy="60" rx="7" ry="16" transform="rotate(-18 78 60)" fill="#1e293b"/>
                <ellipse cx="38" cy="88" rx="9" ry="4.5" fill="#f59e0b"/>
                <ellipse cx="62" cy="88" rx="9" ry="4.5" fill="#f59e0b"/>
                <ellipse cx="50" cy="57" rx="${bodyRx}" ry="33" fill="#1e293b"/>
                <ellipse cx="50" cy="63" rx="${bodyRx - 8}" ry="24" fill="#f8fafc"/>
                <ellipse cx="50" cy="47" rx="22" ry="17" fill="#e2e8f0"/>
                ${renderFaceOverlay(mood, 58)}
                <polygon points="45,51 55,51 50,57" fill="#f59e0b" stroke="#b45309" stroke-width="1"/>
            </svg>
        `;
    }

    function ensureRoot() {
        let root = document.getElementById("suite-companion-root");
        if (!root) {
            root = document.createElement("div");
            root.id = "suite-companion-root";
            root.innerHTML = `
                <div id="companion-pill-layer"></div>
                <div id="companion-walker" class="companion-walker">
                    <div id="companion-popover-layer"></div>
                    <div id="companion-bubble-layer"></div>
                    <div id="companion-stage-layer" class="companion-stage">
                        <div id="companion-footsteps" class="companion-footsteps"></div>
                        <button type="button" id="companion-avatar-btn" class="companion-avatar-btn" aria-label="Open Companion">
                            <canvas id="companion-3d-canvas" class="companion-3d-canvas" width="112" height="112"></canvas>
                            <div id="companion-2d-fallback" class="companion-2d-fallback"></div>
                            <span id="companion-particle" class="companion-particle" style="display:none;"></span>
                            <span id="companion-name-tag" class="companion-name-tag">Pip</span>
                        </button>
                    </div>
                </div>
            `;
            document.body.appendChild(root);
            wireStageInteractions();
        }
        const hasBottomNav = !!document.querySelector(".module-tabs");
        root.classList.toggle("has-bottom-nav", hasBottomNav);
        return root;
    }

    function wireStageInteractions() {
        const btn = document.getElementById("companion-avatar-btn");
        if (!btn) return;

        btn.addEventListener("pointerenter", () => {
            isHovered = true;
            if (controller3d) controller3d.setMotion({ walking: false });
        });
        btn.addEventListener("pointerleave", () => {
            isHovered = false;
        });

        btn.addEventListener("pointerdown", (e) => {
            if (e.button !== 0 && e.pointerType === "mouse") return;
            pointerDown = true;
            dragMoved = false;
            dragStartClientX = e.clientX;
            dragStartClientY = e.clientY;
            dragStartStageX = stageX;
            dragStartStageY = stageY;
            try {
                btn.setPointerCapture(e.pointerId);
            } catch (_) {}
        });

        window.addEventListener("pointermove", (e) => {
            if (pointerDown) {
                const dx = e.clientX - dragStartClientX;
                const dy = dragStartClientY - e.clientY;
                if (!isDragging && Math.hypot(dx, dy) >= 6) {
                    isDragging = true;
                    dragMoved = true;
                    btn.classList.add("is-dragging");
                }
                if (isDragging) {
                    const prevX = stageX;
                    stageX = clampStageX(dragStartStageX + dx);
                    stageY = Math.max(0, Math.min(window.innerHeight - 150, dragStartStageY + dy));
                    if (Math.abs(stageX - prevX) > 0.5) {
                        walkDir = stageX >= prevX ? 1 : -1;
                    }
                    velY = 0;
                    applyWalkerTransform();
                    return;
                }
            }

            // Cursor look tracking
            const rect = btn.getBoundingClientRect();
            const cx = rect.left + rect.width / 2;
            const cy = rect.top + rect.height / 2;
            pointerLookX = Math.max(-0.35, Math.min(0.35, (e.clientX - cx) / 360));
            pointerLookY = Math.max(-0.2, Math.min(0.2, (e.clientY - cy) / 360));
        });

        const endDrag = () => {
            if (!pointerDown) return;
            pointerDown = false;
            if (isDragging) {
                isDragging = false;
                btn.classList.remove("is-dragging");
                suppressNextClick = true;
                setTimeout(() => {
                    suppressNextClick = false;
                }, 60);
                roamTargetX = stageX;
                roamPhase = "idle";
                roamPhaseTimer = 3.5;
                savePosX();
                if (stageY > 1) velY = -40;
            }
        };

        window.addEventListener("pointerup", endDrag);
        window.addEventListener("pointercancel", endDrag);

        btn.addEventListener("click", (e) => {
            if (suppressNextClick || dragMoved) {
                e.preventDefault();
                e.stopPropagation();
                dragMoved = false;
                return;
            }
            window.companionTogglePopover();
        });

        window.addEventListener("resize", () => {
            stageX = clampStageX(stageX);
            roamTargetX = clampStageX(roamTargetX);
            applyWalkerTransform();
            updateEdgeAlignment();
        });
    }

    function applyWalkerTransform() {
        const walker = document.getElementById("companion-walker");
        if (!walker) return;
        walker.style.transform = `translate3d(${stageX.toFixed(1)}px, ${(-stageY).toFixed(1)}px, 0)`;
    }

    function updateEdgeAlignment() {
        const walker = document.getElementById("companion-walker");
        if (!walker) return;
        const flipRight = stageX > window.innerWidth * 0.55;
        walker.classList.toggle("align-right", flipRight);

        const pop = walker.querySelector(".companion-popover");
        if (pop) {
            const popW = Math.min(334, window.innerWidth - 24);
            const desiredLeft = flipRight ? -(popW - getStageWidth()) : 0;
            const minOffset = 12 - stageX;
            const maxOffset = window.innerWidth - 12 - popW - stageX;
            const clampedOffset = Math.max(minOffset, Math.min(maxOffset, desiredLeft));
            pop.style.left = `${clampedOffset.toFixed(0)}px`;
        }
    }

    function spawnFootstepPuff() {
        const container = document.getElementById("companion-footsteps");
        if (!container) return;
        const puff = document.createElement("span");
        puff.className = "companion-footstep-puff";
        puff.style.left = walkDir > 0 ? "26px" : "66px";
        container.appendChild(puff);
        setTimeout(() => puff.remove(), 650);
    }

    function ensure3DController() {
        if (init3dStarted || webglFailed || !window.Companion3D) return;
        const canvas = document.getElementById("companion-3d-canvas");
        if (!canvas) return;
        init3dStarted = true;
        const ctrl = window.Companion3D.create(canvas);
        ctrl.init().then((ok) => {
            if (!ok) {
                webglFailed = true;
                controller3d = null;
                updateAvatarVisualMode();
                return;
            }
            controller3d = ctrl;
            updateAvatarVisualMode();
            sync3DState();
        });
    }

    function isUsing3D() {
        const s = (compState && compState.settings) || {};
        return (s.render_mode || "3d") === "3d" && !webglFailed && !!(controller3d && controller3d.ready);
    }

    function updateAvatarVisualMode() {
        const btn = document.getElementById("companion-avatar-btn");
        const canvas = document.getElementById("companion-3d-canvas");
        const svgBox = document.getElementById("companion-2d-fallback");
        if (!btn || !canvas || !svgBox) return;

        const use3d = isUsing3D();
        const minimized = !!(compState && compState.settings && compState.settings.minimized && !popoverOpen);

        btn.classList.toggle("is-3d", use3d);
        canvas.style.display = use3d ? "block" : "none";
        svgBox.style.display = use3d ? "none" : "flex";

        if (controller3d) {
            controller3d.setPaused(minimized || !use3d);
        }
    }

    function sync3DState() {
        if (!compState) return;
        const s = compState.settings || {};
        const animal = s.animal || "penguin";
        const mood = compState.mood || "happy";
        const personality = (popoverOpen && popoverTab === "customize" && previewPersonality) ? previewPersonality : (s.personality || "coach");

        if (controller3d && controller3d.ready) {
            controller3d.updateState({ animal, mood, personality });
        }
        const svgBox = document.getElementById("companion-2d-fallback");
        if (svgBox) {
            svgBox.innerHTML = renderAnimalSvg(animal, mood);
        }
    }

    function stepRoamingLoop(now) {
        const dt = Math.min(0.05, Math.max(0.001, (now - lastPhysTs) / 1000));
        lastPhysTs = now;

        const s = (compState && compState.settings) || {};
        const minimized = !!(s.minimized && !popoverOpen);
        const roamEnabled = (s.roam_mode || "roam") === "roam" && !PREFERS_REDUCED_MOTION;

        // Gravity & bounce when dropped above floor
        if (!isDragging && (stageY > 0 || velY !== 0)) {
            velY -= 1650 * dt;
            stageY += velY * dt;
            if (stageY <= 0) {
                stageY = 0;
                if (Math.abs(velY) > 160) {
                    velY = -velY * 0.34;
                } else {
                    velY = 0;
                }
            }
            applyWalkerTransform();
        }

        let walkingNow = false;
        const canRoam = compState && !minimized && roamEnabled && !popoverOpen && !isHovered && !isDragging && stageY === 0;

        if (canRoam) {
            roamPhaseTimer -= dt;
            if (roamPhase === "idle") {
                if (roamPhaseTimer <= 0) {
                    const minX = getMinX();
                    const maxX = getMaxX();
                    if (maxX - minX > 48) {
                        let candidate = minX + Math.random() * (maxX - minX);
                        if (Math.abs(candidate - stageX) < 70) {
                            candidate = stageX < (minX + maxX) / 2
                                ? Math.min(maxX, stageX + 120 + Math.random() * 160)
                                : Math.max(minX, stageX - 120 - Math.random() * 160);
                        }
                        roamTargetX = clampStageX(candidate);
                        walkDir = roamTargetX >= stageX ? 1 : -1;
                        walkSpeed = 48 + Math.random() * 22;
                        roamPhase = "walk";
                        roamPhaseTimer = 10;
                    } else {
                        roamPhaseTimer = 6;
                    }
                }
            } else if (roamPhase === "walk") {
                const dist = roamTargetX - stageX;
                if (Math.abs(dist) <= 3 || roamPhaseTimer <= 0) {
                    stageX = clampStageX(stageX);
                    roamPhase = "idle";
                    roamPhaseTimer = 5.5 + Math.random() * 6.5;
                    savePosX();
                    // Occasional tiny celebratory trick when arriving
                    if (controller3d && controller3d.ready && Math.random() < 0.25) {
                        const pMeta = PERSONALITY_META[s.personality] || PERSONALITY_META.coach;
                        const t = pMeta.tricks[Math.floor(Math.random() * pMeta.tricks.length)];
                        controller3d.playTrick(t);
                    }
                } else {
                    walkingNow = true;
                    walkDir = dist >= 0 ? 1 : -1;
                    stageX = clampStageX(stageX + walkDir * walkSpeed * dt);
                    applyWalkerTransform();
                    updateEdgeAlignment();

                    footstepTimer -= dt;
                    if (footstepTimer <= 0) {
                        footstepTimer = 0.28;
                        spawnFootstepPuff();
                    }
                }
            }
        } else if (roamPhase === "walk") {
            roamPhase = "idle";
            roamPhaseTimer = 3.0;
        }

        const btn = document.getElementById("companion-avatar-btn");
        if (btn) {
            btn.classList.toggle("is-walking", walkingNow);
            btn.classList.toggle("walk-left", walkingNow && walkDir < 0);
        }

        if (controller3d && controller3d.ready) {
            controller3d.setMotion({
                walking: walkingNow,
                dir: walkDir,
                speedRatio: walkingNow ? walkSpeed / 70 : 0,
                airborne: stageY > 4,
                dragging: isDragging,
                lookX: pointerLookX,
                lookY: pointerLookY,
            });
        }

        requestAnimationFrame(stepRoamingLoop);
    }

    requestAnimationFrame(stepRoamingLoop);

    function renderCompanion() {
        if (!compState) return;
        ensureRoot();

        const s = compState.settings || {};
        const st = compState.stats || {};
        const mood = compState.mood || "happy";
        const nudges = compState.nudges || [];
        const activeNudge = nudges.length > 0 ? nudges[nudgeIndex % nudges.length] : null;
        const meta = ANIMAL_META[s.animal] || ANIMAL_META.penguin;
        const pKey = s.personality || "coach";
        const pMeta = PERSONALITY_META[pKey] || PERSONALITY_META.coach;

        const pillLayer = document.getElementById("companion-pill-layer");
        const walker = document.getElementById("companion-walker");
        const popLayer = document.getElementById("companion-popover-layer");
        const bubbleLayer = document.getElementById("companion-bubble-layer");
        const avatarBtn = document.getElementById("companion-avatar-btn");
        const particleEl = document.getElementById("companion-particle");
        const nameTagEl = document.getElementById("companion-name-tag");

        if (s.minimized && !popoverOpen) {
            if (walker) walker.style.display = "none";
            if (pillLayer) {
                pillLayer.style.display = "block";
                pillLayer.innerHTML = `
                    <button type="button" class="companion-pill-btn" onclick="companionTogglePopover()" title="Open ${escapeHtml(s.name)}">
                        <span>${meta.emoji}</span>
                        <span>${escapeHtml(s.name)}</span>
                        <span>${MOOD_PARTICLES[mood] || "😊"}</span>
                    </button>
                `;
            }
            updateAvatarVisualMode();
            return;
        }

        if (pillLayer) {
            pillLayer.style.display = "none";
            pillLayer.innerHTML = "";
        }
        if (walker) walker.style.display = "block";

        stageX = clampStageX(stageX);
        applyWalkerTransform();

        if (avatarBtn) {
            avatarBtn.className = `companion-avatar-btn mood-${mood}${isUsing3D() ? " is-3d" : ""}`;
            avatarBtn.title = `${s.name || "Pip"} — ${compState.mood_label || mood} (${pMeta.label})`;
        }
        if (nameTagEl) {
            nameTagEl.textContent = s.name || "Pip";
        }
        const particle = MOOD_PARTICLES[mood] || "";
        if (particleEl) {
            if (particle) {
                particleEl.textContent = particle;
                particleEl.style.display = "inline";
            } else {
                particleEl.style.display = "none";
            }
        }

        ensure3DController();
        sync3DState();
        updateAvatarVisualMode();

        // Speech Bubble
        const bubbleText = customPetQuip || (nudgeIndex === 0 && compState.thought ? compState.thought : (activeNudge && activeNudge.text));
        const showBubble = !popoverOpen && !bubbleDismissed && (s.nudges_enabled !== false || customPetQuip) && bubbleText;

        if (bubbleLayer) {
            bubbleLayer.innerHTML = showBubble ? `
                <div class="companion-bubble">
                    <div class="companion-bubble-top">
                        <span>${escapeHtml(bubbleText)}</span>
                        <button type="button" class="companion-bubble-close" onclick="companionDismissBubble()" aria-label="Dismiss nudge">✕</button>
                    </div>
                    ${(!customPetQuip && activeNudge) ? `
                        <div class="companion-bubble-actions">
                            <a href="${escapeHtml(activeNudge.action_url || "/tasks/")}" class="companion-nudge-link">${escapeHtml(activeNudge.action_label || "Go")} →</a>
                            ${nudges.length > 1 ? `<button type="button" class="companion-nudge-next" onclick="companionNextNudge()">Next (${(nudgeIndex % nudges.length) + 1}/${nudges.length})</button>` : ""}
                        </div>
                    ` : ""}
                </div>
            ` : "";
        }

        // Popover
        if (!popoverOpen) {
            if (popLayer) popLayer.innerHTML = "";
            updateEdgeAlignment();
            return;
        }

        const energyLabel = st.readiness_score !== null && st.readiness_score !== undefined
            ? `Readiness ${st.readiness_score}${st.worked_out_today ? " · Worked out!" : ""}`
            : (st.worked_out_today ? "Worked out today!" : "Synced via Garmin");
        const cIn = st.calories_in || 0;
        const cOut = st.calories_burned || 0;
        const defVal = st.calorie_deficit ?? (cOut - cIn);
        const defSign = defVal >= 0 ? `-${defVal}` : `+${Math.abs(defVal)}`;
        const fuelLabel = `${cIn.toLocaleString()} in · ${cOut.toLocaleString()} out (${defSign} kcal • ${st.balance_label || "On Pace"})`;
        const tasksLabel = `${st.done_today || 0}/${st.due_today || 0} today · ${st.points_today || 0} pts`;

        const extraChips = [];
        if (st.steps_today) extraChips.push(`👟 ${Number(st.steps_today).toLocaleString()} steps`);
        if (st.hydration_oz) extraChips.push(`💧 ${st.hydration_oz} oz`);
        if (st.sleep_hours) extraChips.push(`😴 ${st.sleep_hours}h`);
        if (st.protein_g) extraChips.push(`🥩 ${st.protein_g}g pro`);

        const statusBody = `
            ${compState.thought ? `<div class="comp-thought-box">“${escapeHtml(compState.thought)}”</div>` : ""}
            <div class="comp-meter">
                <div class="comp-meter-row"><span>⚡ Energy &amp; Fitness</span><span>${escapeHtml(energyLabel)}</span></div>
                <div class="comp-track"><div class="comp-fill comp-fill-energy" style="width:${st.energy_pct || 70}%"></div></div>
            </div>
            <div class="comp-meter">
                <div class="comp-meter-row"><span>🔥 Calorie Balance</span><span>${escapeHtml(fuelLabel)}</span></div>
                <div class="comp-track"><div class="comp-fill ${st.hunger_state === "overeaten" ? "comp-fill-fuel-over" : "comp-fill-fuel"}" style="width:${st.fullness_pct || 0}%"></div></div>
            </div>
            <div class="comp-meter">
                <div class="comp-meter-row"><span>✅ Tasks &amp; Habits</span><span>${escapeHtml(tasksLabel)}</span></div>
                <div class="comp-track"><div class="comp-fill comp-fill-tasks" style="width:${st.task_score_pct || 0}%"></div></div>
            </div>
            ${extraChips.length ? `<div class="comp-context-chips">${extraChips.map((c) => `<span>${escapeHtml(c)}</span>`).join("")}</div>` : ""}
            ${activeNudge ? `
                <div class="companion-bubble" style="max-width:100%;border-radius:0.7rem;">
                    <div>${escapeHtml(activeNudge.text)}</div>
                    <div class="companion-bubble-actions">
                        <a href="${escapeHtml(activeNudge.action_url || "/tasks/")}" class="companion-nudge-link">${escapeHtml(activeNudge.action_label || "Open")} →</a>
                        ${nudges.length > 1 ? `<button type="button" class="companion-nudge-next" onclick="companionNextNudge()">Next Nudge</button>` : ""}
                    </div>
                </div>
            ` : ""}
            <div class="comp-actions-row">
                <button type="button" class="comp-btn comp-btn-primary" onclick="companionSwitchPopTab('chat')">💬 Chat</button>
                <button type="button" class="comp-btn" onclick="companionPlayTrick()">🎪 Trick</button>
                <button type="button" class="comp-btn" onclick="companionPet()">❤️ Pet</button>
                <button type="button" class="comp-btn" onclick="companionRefreshAi()" ${refreshingAi ? "disabled" : ""} title="Refresh AI insights">${refreshingAi ? "..." : "✨"}</button>
                <button type="button" class="comp-btn" onclick="companionSetMinimized(${!s.minimized})">${s.minimized ? "Show" : "Hide"}</button>
            </div>
        `;

        const quickPrompts = pMeta.starters || [
            "How's my deficit?",
            "What should I do next?",
            "Am I recovered?",
            "What context do you have?",
        ];
        const chatBody = `
            <div class="comp-chat-log" id="comp-chat-log">
                ${chatHistory.length === 0 ? `
                    <div class="comp-chat-empty">
                        <div>Ask ${escapeHtml(s.name || "me")} (${escapeHtml(pMeta.label)}) about your calorie deficit, recovery, steps, water, or tasks!</div>
                        <div class="comp-chat-starters">
                            ${quickPrompts.map((q) => `<button type="button" class="comp-starter-chip" onclick="companionAskQuick('${escapeHtml(q)}')">${escapeHtml(q)}</button>`).join("")}
                        </div>
                    </div>
                ` : chatHistory.map((m) => `
                    <div class="comp-chat-msg ${m.role === "user" ? "is-user" : "is-bot"}">
                        ${m.role !== "user" ? `<span class="comp-chat-ava">${meta.emoji}</span>` : ""}
                        <div class="comp-chat-bubble">${escapeHtml(m.text)}</div>
                    </div>
                `).join("")}
                ${chatSending ? `
                    <div class="comp-chat-msg is-bot">
                        <span class="comp-chat-ava">${meta.emoji}</span>
                        <div class="comp-chat-bubble is-typing">Thinking...</div>
                    </div>
                ` : ""}
            </div>
            <div class="comp-chat-input-row">
                <input type="text" id="comp-chat-inp" placeholder="Ask ${escapeHtml(s.name || "Pip")}..." maxlength="400" onkeydown="if(event.key==='Enter'){event.preventDefault();companionSendChat();}" ${chatSending ? "disabled" : ""} />
                <button type="button" class="comp-btn comp-btn-primary" onclick="companionSendChat()" ${chatSending ? "disabled" : ""}>Send</button>
                ${chatHistory.length > 0 ? `<button type="button" class="comp-btn" onclick="companionClearChat()" title="Clear chat">✕</button>` : ""}
            </div>
        `;

        const activePreviewPers = previewPersonality || pKey;
        const previewMeta = PERSONALITY_META[activePreviewPers] || PERSONALITY_META.coach;
        const renderMode = s.render_mode || "3d";
        const roamMode = s.roam_mode || "roam";

        const customizeBody = `
            <div class="comp-form-group">
                <label>Choose Companion</label>
                <div class="comp-animal-grid">
                    ${Object.entries(ANIMAL_META).map(([key, info]) => `
                        <button type="button" class="comp-animal-btn ${s.animal === key ? "active" : ""}" onclick="companionPickAnimal('${key}')">
                            ${info.emoji}
                            <span>${info.label}</span>
                        </button>
                    `).join("")}
                </div>
            </div>
            <div class="comp-split-toggles">
                <div class="comp-form-group">
                    <label>Visual Mode</label>
                    <div class="comp-seg-row">
                        <button type="button" class="comp-seg-btn ${renderMode === "3d" ? "active" : ""}" onclick="companionSetRenderMode('3d')">🧊 3D</button>
                        <button type="button" class="comp-seg-btn ${renderMode === "2d" ? "active" : ""}" onclick="companionSetRenderMode('2d')">🎨 2D</button>
                    </div>
                </div>
                <div class="comp-form-group">
                    <label>Movement</label>
                    <div class="comp-seg-row">
                        <button type="button" class="comp-seg-btn ${roamMode === "roam" ? "active" : ""}" onclick="companionSetRoamMode('roam')">🚶 Roam</button>
                        <button type="button" class="comp-seg-btn ${roamMode === "docked" ? "active" : ""}" onclick="companionSetRoamMode('docked')">📌 Dock</button>
                    </div>
                </div>
            </div>
            <div class="comp-form-group">
                <label for="comp-name-inp">Name</label>
                <input type="text" id="comp-name-inp" value="${escapeHtml(s.name || "Pip")}" maxlength="24">
            </div>
            <div class="comp-form-group">
                <label for="comp-pers-sel">Personality</label>
                <select id="comp-pers-sel" onchange="companionPreviewPersonality(this.value)">
                    ${Object.entries(PERSONALITY_META).map(([key, info]) => `
                        <option value="${key}" ${activePreviewPers === key ? "selected" : ""}>${info.emoji} ${info.label}</option>
                    `).join("")}
                </select>
                <div class="comp-pers-preview" id="comp-pers-preview">
                    <div class="comp-pers-preview-desc">${escapeHtml(previewMeta.desc)}</div>
                    <div class="comp-pers-preview-quote">“${escapeHtml(previewMeta.sample)}”</div>
                </div>
            </div>
            <div class="comp-form-group">
                <label for="comp-deficit-inp">Target Calorie Deficit (burned − eaten)</label>
                <input type="number" id="comp-deficit-inp" min="0" max="1500" step="50" value="${s.deficit_target ?? 500}">
            </div>
            <label class="comp-toggle-row">
                <span>Show reminder nudges</span>
                <input type="checkbox" id="comp-nudges-chk" ${s.nudges_enabled !== false ? "checked" : ""}>
            </label>
            <div class="comp-actions-row">
                <button type="button" class="comp-btn comp-btn-primary" onclick="companionSaveCustomization()">Save Companion</button>
            </div>
        `;

        const activeBody = popoverTab === "chat" ? chatBody : (popoverTab === "customize" ? customizeBody : statusBody);

        if (popLayer) {
            popLayer.innerHTML = `
                <div class="companion-popover" role="dialog" aria-label="${escapeHtml(s.name)} Companion Card">
                    <div class="companion-pop-head">
                        <div class="companion-pop-title">
                            <span>${meta.emoji} ${escapeHtml(s.name)}</span>
                            <span class="companion-mood-badge">${escapeHtml(compState.mood_label || mood)}</span>
                            <span class="comp-pers-pill">${pMeta.emoji} ${escapeHtml(pMeta.badge)}</span>
                            ${compState.ai_powered ? `<span class="comp-ai-pill">AI</span>` : ""}
                        </div>
                        <div class="companion-head-actions">
                            <button type="button" class="companion-head-icon-btn" onclick="companionToggleRoamQuick()" title="${roamMode === "roam" ? "Roaming enabled (click to dock)" : "Docked (click to roam)"}">${roamMode === "roam" ? "🚶" : "📌"}</button>
                            <button type="button" class="companion-bubble-close" onclick="companionTogglePopover()" aria-label="Close">✕</button>
                        </div>
                    </div>
                    <div class="companion-pop-tabs">
                        <button type="button" class="companion-pop-tab ${popoverTab === "status" ? "active" : ""}" onclick="companionSwitchPopTab('status')">Status</button>
                        <button type="button" class="companion-pop-tab ${popoverTab === "chat" ? "active" : ""}" onclick="companionSwitchPopTab('chat')">💬 Chat</button>
                        <button type="button" class="companion-pop-tab ${popoverTab === "customize" ? "active" : ""}" onclick="companionSwitchPopTab('customize')">Customize</button>
                    </div>
                    <div class="companion-pop-body">
                        ${activeBody}
                    </div>
                </div>
            `;
        }

        updateEdgeAlignment();

        if (popoverOpen && popoverTab === "chat") {
            const log = document.getElementById("comp-chat-log");
            if (log) log.scrollTop = log.scrollHeight;
            const inp = document.getElementById("comp-chat-inp");
            if (inp && !chatSending) setTimeout(() => inp.focus(), 20);
        }
    }

    async function fetchCompanionState(forceRefresh = false) {
        try {
            const url = forceRefresh ? "/api/companion?refresh=1" : "/api/companion";
            const resp = await fetch(url);
            if (!resp.ok) return;
            const nextState = await resp.json();
            const newDone = nextState && nextState.stats ? Number(nextState.stats.done_today || 0) : null;
            const celebrated = prevDoneToday !== null && newDone !== null && newDone > prevDoneToday;
            if (newDone !== null) prevDoneToday = newDone;

            compState = nextState;
            renderCompanion();

            if (celebrated && controller3d && controller3d.ready) {
                controller3d.playTrick("backflip");
            }
        } catch (_) {
            // Non-blocking widget
        }
    }

    window.refreshCompanion = fetchCompanionState;

    window.companionRefreshAi = async function () {
        refreshingAi = true;
        renderCompanion();
        await fetchCompanionState(true);
        refreshingAi = false;
        customPetQuip = null;
        bubbleDismissed = false;
        nudgeIndex = 0;
        renderCompanion();
    };

    window.companionTogglePopover = function () {
        popoverOpen = !popoverOpen;
        if (!popoverOpen) previewPersonality = null;
        renderCompanion();
    };

    window.companionSwitchPopTab = function (tab) {
        popoverTab = tab;
        if (tab !== "customize") {
            previewPersonality = null;
            sync3DState();
        }
        renderCompanion();
    };

    window.companionDismissBubble = function () {
        bubbleDismissed = true;
        customPetQuip = null;
        renderCompanion();
    };

    window.companionNextNudge = function () {
        nudgeIndex += 1;
        customPetQuip = null;
        bubbleDismissed = false;
        renderCompanion();
    };

    window.companionPlayTrick = function () {
        const s = (compState && compState.settings) || {};
        const pMeta = PERSONALITY_META[s.personality || "coach"] || PERSONALITY_META.coach;
        const tricks = pMeta.tricks || ["backflip", "spin"];
        const chosen = tricks[trickIndex % tricks.length];
        trickIndex += 1;

        if (controller3d && controller3d.ready && isUsing3D()) {
            controller3d.playTrick(chosen);
        } else {
            const btn = document.getElementById("companion-avatar-btn");
            if (btn) {
                btn.classList.add("pet-pop");
                setTimeout(() => btn.classList.remove("pet-pop"), 700);
            }
        }
    };

    window.companionPet = function () {
        const lines = (compState && compState.pet_lines) || ["High-five! ✨"];
        customPetQuip = lines[petIndex % lines.length];
        petIndex += 1;
        popoverOpen = false;
        previewPersonality = null;
        bubbleDismissed = false;
        renderCompanion();

        if (controller3d && controller3d.ready && isUsing3D()) {
            controller3d.playTrick("pet");
        }

        const btn = document.getElementById("companion-avatar-btn");
        if (btn) {
            btn.classList.add("pet-pop");
            const heart = document.createElement("span");
            heart.className = "companion-heart-burst";
            heart.textContent = "❤️";
            btn.appendChild(heart);
            setTimeout(() => {
                btn.classList.remove("pet-pop");
                heart.remove();
            }, 900);
        }
    };

    window.companionPickAnimal = async function (animal) {
        if (!compState) return;
        compState.settings.animal = animal;
        renderCompanion();
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ animal }),
            });
            if (resp.ok) {
                compState = await resp.json();
                renderCompanion();
            }
        } catch (_) {}
    };

    window.companionSetRenderMode = async function (renderMode) {
        if (!compState) return;
        compState.settings.render_mode = renderMode;
        renderCompanion();
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ render_mode: renderMode }),
            });
            if (resp.ok) {
                compState = await resp.json();
                renderCompanion();
            }
        } catch (_) {}
    };

    window.companionSetRoamMode = async function (roamMode) {
        if (!compState) return;
        compState.settings.roam_mode = roamMode;
        renderCompanion();
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ roam_mode: roamMode }),
            });
            if (resp.ok) {
                compState = await resp.json();
                renderCompanion();
            }
        } catch (_) {}
    };

    window.companionToggleRoamQuick = function () {
        const cur = (compState && compState.settings && compState.settings.roam_mode) || "roam";
        window.companionSetRoamMode(cur === "roam" ? "docked" : "roam");
    };

    window.companionPreviewPersonality = function (val) {
        previewPersonality = val;
        sync3DState();
        const box = document.getElementById("comp-pers-preview");
        const meta = PERSONALITY_META[val] || PERSONALITY_META.coach;
        if (box) {
            box.innerHTML = `
                <div class="comp-pers-preview-desc">${escapeHtml(meta.desc)}</div>
                <div class="comp-pers-preview-quote">“${escapeHtml(meta.sample)}”</div>
            `;
        }
    };

    window.companionSetMinimized = async function (minimized) {
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ minimized }),
            });
            if (resp.ok) {
                compState = await resp.json();
                if (minimized) popoverOpen = false;
                renderCompanion();
            }
        } catch (_) {}
    };

    window.companionSaveCustomization = async function () {
        const s = (compState && compState.settings) || {};
        const payload = {
            animal: s.animal || "penguin",
            name: (document.getElementById("comp-name-inp") || {}).value || "Pip",
            personality: (document.getElementById("comp-pers-sel") || {}).value || "coach",
            deficit_target: Number((document.getElementById("comp-deficit-inp") || {}).value || 500),
            nudges_enabled: !!(document.getElementById("comp-nudges-chk") || {}).checked,
            render_mode: s.render_mode || "3d",
            roam_mode: s.roam_mode || "roam",
        };
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            if (resp.ok) {
                compState = await resp.json();
                previewPersonality = null;
                popoverTab = "status";
                bubbleDismissed = false;
                customPetQuip = null;
                nudgeIndex = 0;
                renderCompanion();
                if (controller3d && controller3d.ready && isUsing3D()) {
                    controller3d.playTrick("spin");
                }
            }
        } catch (_) {}
    };

    window.companionAskQuick = function (q) {
        const inp = document.getElementById("comp-chat-inp");
        if (inp) inp.value = q;
        window.companionSendChat(q);
    };

    window.companionClearChat = function () {
        chatHistory = [];
        saveChatHistory();
        renderCompanion();
    };

    window.companionSendChat = async function (overrideMsg) {
        if (chatSending) return;
        const inp = document.getElementById("comp-chat-inp");
        const msg = String(overrideMsg !== undefined ? overrideMsg : (inp ? inp.value : "")).trim();
        if (!msg) return;

        const prevHistory = chatHistory.slice(-8);
        chatHistory.push({ role: "user", text: msg });
        saveChatHistory();
        chatSending = true;
        renderCompanion();

        try {
            const resp = await fetch("/api/companion/chat", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message: msg, history: prevHistory }),
            });
            if (resp.ok) {
                const data = await resp.json();
                chatHistory.push({ role: "assistant", text: data.reply || "..." });
                if (data.mood && compState) compState.mood = data.mood;
            } else {
                chatHistory.push({ role: "assistant", text: "Hmm, I tripped over a wire. Try asking again!" });
            }
        } catch (_) {
            chatHistory.push({ role: "assistant", text: "Couldn't reach the server right now." });
        } finally {
            chatSending = false;
            saveChatHistory();
            renderCompanion();
        }
    };

    document.addEventListener("DOMContentLoaded", () => fetchCompanionState(false));
})();
