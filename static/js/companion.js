(function () {
    "use strict";

    let compState = null;
    let popoverOpen = false;
    let popoverTab = "status"; // "status" | "chat" | "memory" | "customize"
    let bubbleDismissed = false;
    let bubbleShownAt = performance.now();
    let lastBubbleText = "";
    let nudgeIndex = 0;
    let petIndex = 0;
    let trickIndex = 0;
    let customPetQuip = null;
    let refreshingAi = false;
    let chatSending = false;
    let prevDoneToday = null;
    let quickActionBusy = false;

    // Per-page-load random seed
    let pageSeed = Math.random().toString(36).slice(2, 10);

    // Preview state in Customize tab
    let previewPersonality = null;

    // 3D WebGL controller
    let controller3d = null;
    let init3dStarted = false;
    let webglFailed = false;

    // Roaming, hopping & auto-yield state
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
        return 14;
    })();
    let stageY = 0; // height above floor in px (positive = up)
    let basePerchY = 0; // resting sidebar perch height
    let targetPerchY = 0;
    let velY = 0;
    let roamTargetX = stageX;
    let roamPhase = "idle"; // "idle" | "walk"
    let roamPhaseTimer = 4.2;
    let walkDir = 1;
    let walkSpeed = 58;
    let footstepTimer = 0;

    // Discrete hop trajectory for Frog & Clippy
    let hopActive = false;
    let hopElapsed = 0;
    let hopDuration = 0.74;
    let hopStartX = stageX;
    let hopEndX = stageX;
    let hopStartY = 0;
    let hopEndY = 0;
    let hopPhase = 0;

    // Non-intrusive interaction awareness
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
    let userScrollingUntil = 0;
    let externalInputFocused = false;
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

    function detectPageContext() {
        const path = window.location.pathname || "/";
        if (path.startsWith("/fitness")) {
            const h = (window.location.hash || "").replace("#", "");
            return h ? `fitness:${h}` : "fitness";
        }
        if (path.startsWith("/newspaper")) return "newspaper";
        if (path.startsWith("/tasks")) {
            const tab = new URLSearchParams(window.location.search).get("tab");
            return tab ? `tasks:${tab}` : "tasks";
        }
        return "home";
    }

    const ANIMAL_META = {
        penguin: { emoji: "🐧", label: "Penguin" },
        fox: { emoji: "🦊", label: "Fox" },
        cat: { emoji: "🐱", label: "Cat" },
        shiba: { emoji: "🐶", label: "Shiba" },
        frog: { emoji: "🐸", label: "Frog" },
        robot: { emoji: "🤖", label: "Robo-Bot" },
        clippy: { emoji: "📎", label: "Clippy" },
        random: { emoji: "🎲", label: "Random" },
    };

    const PERSONALITY_META = {
        coach: {
            emoji: "🏋️",
            badge: "Coach",
            label: "Motivating Coach",
            desc: "Grounded, steady, practical encouragement. Real next plays without cheesy hype or harshness.",
            sample: "Strong effort today. Lock in 30g protein and knock out one key task before wrapping up.",
            tricks: ["jumping_jacks", "backflip", "spin"],
            starters: ["What's my best next play?", "How's my recovery & fuel?", "What are my running & bike PBs?", "What context do you have?"],
        },
        scientist: {
            emoji: "🧪",
            badge: "Scientist",
            label: "Data Scientist",
            desc: "Quantified-self n=1 analyst. Cites exact ratios, calorie deltas, HRV, and highest-ROI interventions.",
            sample: "Deficit is -480 kcal (-20 vs target), protein density 42g/1k kcal. +16 oz water raises adherence.",
            tricks: ["scan", "spin", "backflip"],
            starters: ["Run my daily telemetry", "How's my deficit & protein?", "Compare my workouts last 30d", "Summarize my 7-day trends"],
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
        clippy: {
            emoji: "📎",
            badge: "Clippy",
            label: "90s Office Assistant",
            desc: "Nostalgic Microsoft paperclip energy: 'It looks like you're...' backed by your real suite stats.",
            sample: "It looks like you're 16 oz short on water! Want me to log a quick glass right now?",
            tricks: ["clippy_twist", "spin", "pet"],
            starters: ["It looks like I need a plan", "What did you notice today?", "Check my deficit & protein", "Remember a preference for me"],
        },
        random: {
            emoji: "🎲",
            badge: "Random",
            label: "Surprise Me (Random each load)",
            desc: "Rolls a fresh personality every time you load a page so your companion stays surprising and fun.",
            sample: "Every page refresh brings a new vibe — Coach, Scientist, Clippy, or Witty Sidekick!",
            tricks: ["backflip", "spin"],
            starters: ["Who are you today?", "What should I do next?", "How's my deficit?", "What context do you have?"],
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
        return 10;
    }

    function getMaxX() {
        return Math.max(20, window.innerWidth - getStageWidth() - 10);
    }

    function clampStageX(x) {
        return Math.max(getMinX(), Math.min(getMaxX(), x));
    }

    function measureLayoutZones() {
        const stageW = getStageWidth();
        const maxX = getMaxX();
        const mainEl = document.querySelector(".container, .np-shell, .tm-app, main");
        if (!mainEl) {
            return {
                hasSideGutters: false,
                leftRange: [10, Math.min(48, maxX)],
                rightRange: [Math.max(10, maxX - 48), maxX],
                rect: null,
            };
        }
        const rect = mainEl.getBoundingClientRect();
        const leftGutterMax = Math.floor(rect.left - stageW - 8);
        const rightGutterMin = Math.ceil(rect.right + 8);
        const hasLeft = leftGutterMax >= 12;
        const hasRight = rightGutterMin <= maxX - 6;
        return {
            hasSideGutters: hasLeft || hasRight,
            hasLeft,
            hasRight,
            leftRange: hasLeft ? [10, leftGutterMax] : [10, Math.min(38, maxX)],
            rightRange: hasRight ? [rightGutterMin, maxX] : [Math.max(10, maxX - 38), maxX],
            rect,
        };
    }

    function isOverCenterContent() {
        const zones = measureLayoutZones();
        if (!zones.rect) return false;
        const stageW = getStageWidth();
        return stageX + stageW > zones.rect.left + 8 && stageX < zones.rect.right - 8;
    }

    function hasOpenAppModal() {
        return !!document.querySelector(".modal.active, .tm-modal-backdrop.open, .np-modal.open");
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

        if (animal === "clippy") {
            return `
                <svg class="companion-svg" viewBox="0 0 100 100" aria-hidden="true">
                    <path d="M36 52 L36 28 A14 14 0 0 1 64 28 L64 70 A18 18 0 0 1 28 70 L28 32 A22 22 0 0 1 72 32 L72 62" fill="none" stroke="#cbd5e1" stroke-width="7.5" stroke-linecap="round"/>
                    <path d="M36 52 L36 28 A14 14 0 0 1 64 28 L64 70 A18 18 0 0 1 28 70 L28 32 A22 22 0 0 1 72 32 L72 62" fill="none" stroke="#f8fafc" stroke-width="2.5" stroke-linecap="round" opacity="0.7"/>
                    <path d="M28 24 Q37 18 45 24" fill="none" stroke="#0f172a" stroke-width="3.6" stroke-linecap="round"/>
                    <path d="M55 24 Q63 18 72 24" fill="none" stroke="#0f172a" stroke-width="3.6" stroke-linecap="round"/>
                    <g class="comp-eyes">
                        <ellipse cx="38" cy="39" rx="8.5" ry="10.5" fill="#ffffff" stroke="#1e293b" stroke-width="2"/>
                        <ellipse cx="62" cy="39" rx="8.5" ry="10.5" fill="#ffffff" stroke="#1e293b" stroke-width="2"/>
                        <circle cx="39" cy="40" r="4.2" fill="#0f172a"/>
                        <circle cx="61" cy="40" r="4.2" fill="#0f172a"/>
                        <circle cx="37.5" cy="38.5" r="1.4" fill="#ffffff"/>
                        <circle cx="59.5" cy="38.5" r="1.4" fill="#ffffff"/>
                    </g>
                </svg>
            `;
        }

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
                        <ellipse cx="34" cy="33" rx="3.6" ry="2.4" fill="#0f172a"/>
                        <ellipse cx="66" cy="33" rx="3.6" ry="2.4" fill="#0f172a"/>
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
                            <span id="companion-quiet-dot" class="companion-quiet-dot" style="display:none;" title="Hover to read message">💬</span>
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
            bubbleShownAt = performance.now();
            if (controller3d) controller3d.setMotion({ walking: false });
            updateBubbleVisibility();
        });
        btn.addEventListener("pointerleave", () => {
            isHovered = false;
            updateBubbleVisibility();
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
                    hopActive = false;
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
                basePerchY = stageY > 40 && !isOverCenterContent() ? stageY : 0;
                targetPerchY = basePerchY;
                roamPhase = "idle";
                roamPhaseTimer = 4.0;
                savePosX();
                if (stageY > basePerchY + 2) velY = -40;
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

        window.addEventListener("scroll", () => {
            userScrollingUntil = performance.now() + 1800;
        }, { passive: true });

        document.addEventListener("focusin", (e) => {
            const root = document.getElementById("suite-companion-root");
            if (!root || root.contains(e.target)) return;
            const tag = (e.target && e.target.tagName) || "";
            if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
                externalInputFocused = true;
            }
        });
        document.addEventListener("focusout", () => {
            setTimeout(() => {
                const active = document.activeElement;
                const root = document.getElementById("suite-companion-root");
                if (!active || (root && root.contains(active))) {
                    externalInputFocused = false;
                    return;
                }
                const tag = active.tagName || "";
                externalInputFocused = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
            }, 20);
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
            const popW = Math.min(340, window.innerWidth - 24);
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

    function getActiveAnimal() {
        if (!compState) return "penguin";
        return compState.active_animal || (compState.settings && compState.settings.animal !== "random" ? compState.settings.animal : "penguin");
    }

    function getActivePersonality() {
        if (!compState) return "coach";
        return compState.active_personality || (compState.settings && compState.settings.personality !== "random" ? compState.settings.personality : "coach");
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
        const animal = getActiveAnimal();
        const mood = compState.mood || "happy";
        let personality = getActivePersonality();
        if (popoverOpen && popoverTab === "customize" && previewPersonality && previewPersonality !== "random") {
            personality = previewPersonality;
        }

        if (controller3d && controller3d.ready) {
            controller3d.updateState({ animal, mood, personality });
        }
        const svgBox = document.getElementById("companion-2d-fallback");
        if (svgBox) {
            svgBox.innerHTML = renderAnimalSvg(animal, mood);
        }
    }

    function shouldTuckBubble(walkingNow) {
        if (popoverOpen || bubbleDismissed) return false;
        if (isHovered || customPetQuip) return false;
        if (walkingNow || isDragging) return true;
        if (isOverCenterContent()) return true;
        if (performance.now() < userScrollingUntil) return true;
        if (externalInputFocused || hasOpenAppModal()) return true;
        if (performance.now() - bubbleShownAt > 10500) return true;
        return false;
    }

    function updateBubbleVisibility(walkingNow = false) {
        const bubbleLayer = document.getElementById("companion-bubble-layer");
        const quietDot = document.getElementById("companion-quiet-dot");
        if (!bubbleLayer || !quietDot) return;
        const hasBubble = bubbleLayer.childElementCount > 0;
        if (!hasBubble || popoverOpen) {
            bubbleLayer.classList.remove("is-tucked");
            quietDot.style.display = "none";
            return;
        }
        const tuck = shouldTuckBubble(walkingNow);
        bubbleLayer.classList.toggle("is-tucked", tuck);
        quietDot.style.display = tuck ? "inline-flex" : "none";
    }

    function pickNextRoamDestination(roamMode, forceOpposite = false) {
        const zones = measureLayoutZones();
        const midX = window.innerWidth / 2;
        const onLeft = stageX < midX;

        if (roamMode === "sidebars") {
            let goRight;
            if (forceOpposite) {
                goRight = onLeft;
            } else if (zones.hasSideGutters) {
                if (onLeft && !zones.hasLeft && zones.hasRight) goRight = true;
                else if (!onLeft && !zones.hasRight && zones.hasLeft) goRight = false;
                else goRight = Math.random() < 0.16 ? onLeft : !onLeft;
            } else {
                goRight = Math.random() < 0.2 ? onLeft : !onLeft;
            }

            const range = goRight ? zones.rightRange : zones.leftRange;
            const span = Math.max(0, range[1] - range[0]);
            roamTargetX = clampStageX(range[0] + Math.random() * span);

            const switchingSides = goRight === onLeft;
            if (!switchingSides && zones.hasSideGutters && window.innerHeight > 540) {
                const perches = [0, 95, 190].filter((y) => y < window.innerHeight - 230);
                targetPerchY = perches[Math.floor(Math.random() * perches.length)] || 0;
            } else {
                targetPerchY = 0;
            }
        } else {
            const minX = getMinX();
            const maxX = getMaxX();
            let candidate = minX + Math.random() * Math.max(1, maxX - minX);
            if (Math.abs(candidate - stageX) < 70) {
                candidate = stageX < midX
                    ? Math.min(maxX, stageX + 120 + Math.random() * 140)
                    : Math.max(minX, stageX - 120 - Math.random() * 140);
            }
            roamTargetX = clampStageX(candidate);
            targetPerchY = 0;
        }

        walkDir = roamTargetX >= stageX ? 1 : -1;
        walkSpeed = 50 + Math.random() * 20;
        roamPhase = "walk";
        roamPhaseTimer = 11;
        hopActive = false;
    }

    function stepRoamingLoop(now) {
        const dt = Math.min(0.05, Math.max(0.001, (now - lastPhysTs) / 1000));
        lastPhysTs = now;

        const s = (compState && compState.settings) || {};
        const minimized = !!(s.minimized && !popoverOpen);
        const roamMode = s.roam_mode || "sidebars";
        const roamEnabled = roamMode !== "docked" && !PREFERS_REDUCED_MOTION;
        const activeAnimal = getActiveAnimal();
        const isHopper = activeAnimal === "frog" || activeAnimal === "clippy";

        // Gravity & bounce when dropped above target perch
        if (!isDragging && !hopActive && (stageY > basePerchY + 0.5 || velY !== 0)) {
            velY -= 1650 * dt;
            stageY += velY * dt;
            if (stageY <= basePerchY) {
                stageY = basePerchY;
                if (Math.abs(velY) > 160) {
                    velY = -velY * 0.34;
                } else {
                    velY = 0;
                }
            }
            applyWalkerTransform();
        }

        let walkingNow = false;
        const canRoam = compState && !minimized && roamEnabled && !popoverOpen && !isHovered && !isDragging && velY === 0;

        if (canRoam) {
            roamPhaseTimer -= dt;
            if (roamPhase === "idle") {
                if (roamPhaseTimer <= 0) {
                    if (getMaxX() - getMinX() > 40) {
                        pickNextRoamDestination(roamMode, false);
                    } else {
                        roamPhaseTimer = 6;
                    }
                }
            } else if (roamPhase === "walk") {
                const dist = roamTargetX - stageX;
                const distY = targetPerchY - basePerchY;
                const arrived = !hopActive && Math.abs(dist) <= 4 && Math.abs(distY) <= 4;

                if (arrived || (roamPhaseTimer <= 0 && !hopActive)) {
                    stageX = clampStageX(stageX);
                    basePerchY = targetPerchY;
                    stageY = basePerchY;
                    roamPhase = "idle";
                    roamPhaseTimer = 5.5 + Math.random() * 6.5;
                    hopPhase = 0;
                    applyWalkerTransform();
                    savePosX();

                    if (controller3d && controller3d.ready && Math.random() < 0.28) {
                        if (activeAnimal === "frog") controller3d.playTrick("ribbit");
                        else if (activeAnimal === "clippy") controller3d.playTrick("clippy_twist");
                        else {
                            const pMeta = PERSONALITY_META[getActivePersonality()] || PERSONALITY_META.coach;
                            const t = pMeta.tricks[Math.floor(Math.random() * pMeta.tricks.length)];
                            controller3d.playTrick(t);
                        }
                    }
                } else if (isHopper) {
                    walkingNow = true;
                    if (!hopActive) {
                        hopActive = true;
                        hopElapsed = 0;
                        hopDuration = activeAnimal === "frog" ? 0.72 : 0.62;
                        hopStartX = stageX;
                        hopStartY = stageY;
                        const maxStep = 76;
                        const stepX = Math.abs(dist) <= maxStep ? dist : Math.sign(dist) * maxStep;
                        hopEndX = clampStageX(stageX + stepX);
                        const remainingHops = Math.max(1, Math.ceil(Math.abs(dist) / maxStep));
                        hopEndY = remainingHops <= 1 ? targetPerchY : stageY + (targetPerchY - stageY) / remainingHops;
                        walkDir = hopEndX >= hopStartX ? 1 : -1;
                    }

                    hopElapsed += dt;
                    hopPhase = Math.min(1, hopElapsed / hopDuration);

                    if (hopPhase < 0.24) {
                        stageX = hopStartX;
                        stageY = hopStartY;
                    } else if (hopPhase < 0.82) {
                        const au = (hopPhase - 0.24) / 0.58;
                        stageX = hopStartX + (hopEndX - hopStartX) * au;
                        const arcHeight = activeAnimal === "frog" ? 30 : 22;
                        stageY = hopStartY + (hopEndY - hopStartY) * au + Math.sin(au * Math.PI) * arcHeight;
                    } else {
                        if (stageX !== hopEndX) {
                            spawnFootstepPuff();
                        }
                        stageX = hopEndX;
                        stageY = hopEndY;
                    }

                    applyWalkerTransform();
                    updateEdgeAlignment();

                    if (hopPhase >= 1) {
                        hopActive = false;
                        hopPhase = 0;
                        basePerchY = stageY;
                    }
                } else {
                    walkingNow = true;
                    walkDir = dist >= 0 ? 1 : -1;
                    stageX = clampStageX(stageX + walkDir * walkSpeed * dt);
                    if (Math.abs(distY) > 1) {
                        stageY += Math.sign(distY) * Math.min(Math.abs(distY), 38 * dt);
                        basePerchY = stageY;
                    }
                    applyWalkerTransform();
                    updateEdgeAlignment();

                    footstepTimer -= dt;
                    if (footstepTimer <= 0) {
                        footstepTimer = 0.28;
                        spawnFootstepPuff();
                    }
                }
            }
        } else if (roamPhase === "walk" && !hopActive) {
            roamPhase = "idle";
            roamPhaseTimer = 2.8;
        }

        const btn = document.getElementById("companion-avatar-btn");
        if (btn) {
            btn.classList.toggle("is-walking", walkingNow);
            btn.classList.toggle("walk-left", walkingNow && walkDir < 0);
        }

        updateBubbleVisibility(walkingNow);

        if (controller3d && controller3d.ready) {
            controller3d.setMotion({
                walking: walkingNow,
                dir: walkDir,
                speedRatio: walkingNow ? walkSpeed / 70 : 0,
                hopPhase,
                perched: stageY > 12 && !walkingNow && !isDragging,
                airborne: stageY > basePerchY + 6 && !hopActive,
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
        const activeAnimal = getActiveAnimal();
        const activePers = getActivePersonality();
        const meta = ANIMAL_META[activeAnimal] || ANIMAL_META.penguin;
        const pMeta = PERSONALITY_META[activePers] || PERSONALITY_META.coach;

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
            avatarBtn.title = `${s.name || "Pip"} (${meta.label}) — ${compState.mood_label || mood} (${pMeta.label})`;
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
        if (bubbleText && bubbleText !== lastBubbleText) {
            lastBubbleText = bubbleText;
            bubbleShownAt = performance.now();
        }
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
                            ${activeNudge.task_id ? `<button type="button" class="companion-nudge-done" onclick="companionCompleteQuickTask('${escapeHtml(activeNudge.task_id)}')">✓ Done</button>` : ""}
                            ${nudges.length > 1 ? `<button type="button" class="companion-nudge-next" onclick="companionNextNudge()">Next (${(nudgeIndex % nudges.length) + 1}/${nudges.length})</button>` : ""}
                            <button type="button" class="companion-nudge-next" onclick="companionHopOtherSide()" title="Hop to other side">⇄</button>
                        </div>
                    ` : ""}
                </div>
            ` : "";
        }
        updateBubbleVisibility(false);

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

        const quickTasks = compState.quick_tasks || [];
        const quickActionsHtml = `
            <div class="comp-quick-actions-bar">
                <button type="button" class="comp-quick-chip comp-quick-water" onclick="companionQuickWater(16)" ${quickActionBusy ? "disabled" : ""}>💧 +16 oz Water</button>
                ${quickTasks.map((qt) => `
                    <button type="button" class="comp-quick-chip" onclick="companionCompleteQuickTask('${escapeHtml(qt.id)}')" ${quickActionBusy ? "disabled" : ""} title="Check off ${escapeHtml(qt.title)}">
                        ✓ ${escapeHtml(qt.title)}${qt.progress ? ` (${escapeHtml(qt.progress)})` : ""}
                    </button>
                `).join("")}
            </div>
        `;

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
            ${quickActionsHtml}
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
                        <div>Ask ${escapeHtml(s.name || "me")} (${escapeHtml(pMeta.label)}) about your deficit, recovery, 7-day trends, or say "Remember that..." to save a note!</div>
                        <div class="comp-chat-starters">
                            ${quickPrompts.map((q) => `<button type="button" class="comp-starter-chip" onclick="companionAskQuick('${escapeHtml(q)}')">${escapeHtml(q)}</button>`).join("")}
                        </div>
                    </div>
                ` : chatHistory.map((m) => `
                    <div class="comp-chat-msg ${m.role === "user" ? "is-user" : "is-bot"}">
                        ${m.role !== "user" ? `<span class="comp-chat-ava">${meta.emoji}</span>` : ""}
                        <div>
                            <div class="comp-chat-bubble">${escapeHtml(m.text)}</div>
                            ${m.looked_up && m.looked_up.length ? `<div class="comp-chat-lookup-note">🔍 Looked up: ${escapeHtml(m.looked_up.join(" · "))}</div>` : ""}
                            ${m.remembered ? `<div class="comp-chat-mem-note">🧠 Saved to memory: "${escapeHtml(m.remembered)}"</div>` : ""}
                        </div>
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

        const memories = compState.memories || [];
        const memoryBody = `
            <div class="comp-pers-preview-desc" style="color:#94a3b8;">
                Things ${escapeHtml(s.name || "Pip")} remembers across days &amp; conversations (or just say <em>"Remember that..."</em> in Chat).
            </div>
            <div class="comp-memory-list">
                ${memories.length === 0 ? `<div class="comp-chat-empty">No saved memories yet — add a goal, injury note, or preference below!</div>` : memories.slice().reverse().map((m) => `
                    <div class="comp-memory-item">
                        <div>
                            <div class="comp-memory-text">${escapeHtml(m.text)}</div>
                            ${m.created_at ? `<div class="comp-memory-date">${escapeHtml(m.created_at)}</div>` : ""}
                        </div>
                        <button type="button" class="comp-memory-del" onclick="companionDeleteMemory('${escapeHtml(m.id)}')" aria-label="Delete memory">✕</button>
                    </div>
                `).join("")}
            </div>
            <div class="comp-chat-input-row">
                <input type="text" id="comp-mem-inp" placeholder="e.g. Left knee sore — bike only this week" maxlength="160" onkeydown="if(event.key==='Enter'){event.preventDefault();companionAddMemory();}" />
                <button type="button" class="comp-btn comp-btn-primary" onclick="companionAddMemory()">Save</button>
            </div>
        `;

        const selectedAnimal = s.animal || "penguin";
        const selectedPers = previewPersonality || s.personality || "coach";
        const previewMeta = PERSONALITY_META[selectedPers] || PERSONALITY_META.coach;
        const renderMode = s.render_mode || "3d";
        const roamMode = s.roam_mode || "sidebars";
        const hasRandom = selectedAnimal === "random" || (s.personality === "random");

        const customizeBody = `
            <div class="comp-form-group">
                <div style="display:flex;align-items:center;justify-content:space-between;">
                    <label>Choose Companion</label>
                    ${hasRandom ? `<button type="button" class="companion-reroll-btn" onclick="companionRerollRandom()">🎲 Reroll Now</button>` : ""}
                </div>
                <div class="comp-animal-grid">
                    ${Object.entries(ANIMAL_META).map(([key, info]) => `
                        <button type="button" class="comp-animal-btn ${selectedAnimal === key ? "active" : ""}" onclick="companionPickAnimal('${key}')">
                            ${info.emoji}
                            <span>${info.label}</span>
                        </button>
                    `).join("")}
                </div>
            </div>
            <div class="comp-form-group">
                <label>Movement</label>
                <div class="comp-seg-row comp-seg-row-3">
                    <button type="button" class="comp-seg-btn ${roamMode === "sidebars" ? "active" : ""}" onclick="companionSetRoamMode('sidebars')">🌿 Sidebars</button>
                    <button type="button" class="comp-seg-btn ${roamMode === "roam" ? "active" : ""}" onclick="companionSetRoamMode('roam')">🚶 Floor</button>
                    <button type="button" class="comp-seg-btn ${roamMode === "docked" ? "active" : ""}" onclick="companionSetRoamMode('docked')">📌 Dock</button>
                </div>
            </div>
            <div class="comp-form-group">
                <label>Visual Mode</label>
                <div class="comp-seg-row">
                    <button type="button" class="comp-seg-btn ${renderMode === "3d" ? "active" : ""}" onclick="companionSetRenderMode('3d')">🧊 3D WebGL</button>
                    <button type="button" class="comp-seg-btn ${renderMode === "2d" ? "active" : ""}" onclick="companionSetRenderMode('2d')">🎨 2D SVG</button>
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
                        <option value="${key}" ${selectedPers === key ? "selected" : ""}>${info.emoji} ${info.label}</option>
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

        const activeBody =
            popoverTab === "chat" ? chatBody :
            popoverTab === "memory" ? memoryBody :
            popoverTab === "customize" ? customizeBody : statusBody;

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
                            <button type="button" class="companion-head-icon-btn" onclick="companionHopOtherSide()" title="Hop to other side">⇄</button>
                            <button type="button" class="companion-bubble-close" onclick="companionTogglePopover()" aria-label="Close">✕</button>
                        </div>
                    </div>
                    <div class="companion-pop-tabs">
                        <button type="button" class="companion-pop-tab ${popoverTab === "status" ? "active" : ""}" onclick="companionSwitchPopTab('status')">Status</button>
                        <button type="button" class="companion-pop-tab ${popoverTab === "chat" ? "active" : ""}" onclick="companionSwitchPopTab('chat')">💬 Chat</button>
                        <button type="button" class="companion-pop-tab ${popoverTab === "memory" ? "active" : ""}" onclick="companionSwitchPopTab('memory')">🧠${compState.memories_count ? ` (${compState.memories_count})` : ""}</button>
                        <button type="button" class="companion-pop-tab ${popoverTab === "customize" ? "active" : ""}" onclick="companionSwitchPopTab('customize')">⚙️ Setup</button>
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
            const params = new URLSearchParams();
            if (forceRefresh) params.set("refresh", "1");
            params.set("seed", pageSeed);
            params.set("page", detectPageContext());
            const resp = await fetch(`/api/companion?${params.toString()}`);
            if (!resp.ok) return;
            const nextState = await resp.json();
            const newDone = nextState && nextState.stats ? Number(nextState.stats.done_today || 0) : null;
            const celebrated = prevDoneToday !== null && newDone !== null && newDone > prevDoneToday;
            if (newDone !== null) prevDoneToday = newDone;

            compState = nextState;
            renderCompanion();

            if (celebrated && controller3d && controller3d.ready) {
                const activeAnimal = getActiveAnimal();
                controller3d.playTrick(activeAnimal === "frog" ? "ribbit" : "backflip");
            }
        } catch (_) {}
    }

    window.refreshCompanion = fetchCompanionState;

    window.companionRefreshAi = async function () {
        refreshingAi = true;
        renderCompanion();
        await fetchCompanionState(true);
        refreshingAi = false;
        customPetQuip = null;
        bubbleDismissed = false;
        bubbleShownAt = performance.now();
        nudgeIndex = 0;
        renderCompanion();
    };

    window.companionRerollRandom = async function () {
        pageSeed = Math.random().toString(36).slice(2, 10);
        await fetchCompanionState(false);
        if (controller3d && controller3d.ready && isUsing3D()) {
            const a = getActiveAnimal();
            controller3d.playTrick(a === "frog" ? "ribbit" : a === "clippy" ? "clippy_twist" : "spin");
        }
    };

    window.companionHopOtherSide = function () {
        const roamMode = (compState && compState.settings && compState.settings.roam_mode) || "sidebars";
        popoverOpen = false;
        renderCompanion();
        pickNextRoamDestination(roamMode === "docked" ? "sidebars" : roamMode, true);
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
        bubbleShownAt = performance.now();
        renderCompanion();
    };

    window.companionPlayTrick = function () {
        const activeAnimal = getActiveAnimal();
        const pMeta = PERSONALITY_META[getActivePersonality()] || PERSONALITY_META.coach;
        const pool = activeAnimal === "frog"
            ? ["ribbit", "backflip", "spin"]
            : activeAnimal === "clippy"
            ? ["clippy_twist", "spin", "backflip"]
            : pMeta.tricks;
        const chosen = pool[trickIndex % pool.length];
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
        bubbleShownAt = performance.now();
        renderCompanion();

        if (controller3d && controller3d.ready && isUsing3D()) {
            controller3d.playTrick(getActiveAnimal() === "frog" ? "ribbit" : "pet");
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

    window.companionQuickWater = async function (oz = 16) {
        if (quickActionBusy) return;
        quickActionBusy = true;
        renderCompanion();
        try {
            const resp = await fetch("/api/companion/quick_water", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ounces: oz, seed: pageSeed, page: detectPageContext() }),
            });
            if (resp.ok) {
                const data = await resp.json();
                if (data.companion) compState = data.companion;
                if (controller3d && controller3d.ready && isUsing3D()) {
                    controller3d.playTrick(getActiveAnimal() === "frog" ? "ribbit" : "pet");
                }
            }
        } catch (_) {}
        quickActionBusy = false;
        renderCompanion();
    };

    window.companionCompleteQuickTask = async function (taskId) {
        if (!taskId || quickActionBusy) return;
        quickActionBusy = true;
        renderCompanion();
        try {
            if (typeof window.handleCheckTap === "function") {
                await window.handleCheckTap(taskId, 1);
            } else {
                await fetch(`/tasks/api/tasks/${encodeURIComponent(taskId)}/complete`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ delta: 1 }),
                });
            }
            await fetchCompanionState(false);
        } catch (_) {}
        quickActionBusy = false;
        renderCompanion();
    };

    window.companionAddMemory = async function () {
        const inp = document.getElementById("comp-mem-inp");
        const text = inp ? inp.value.trim() : "";
        if (text.length < 3) return;
        try {
            const resp = await fetch("/api/companion/memory", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ text }),
            });
            if (resp.ok) {
                const data = await resp.json();
                if (compState) {
                    compState.memories = data.memories || [];
                    compState.memories_count = compState.memories.length;
                }
                renderCompanion();
            }
        } catch (_) {}
    };

    window.companionDeleteMemory = async function (memId) {
        try {
            const resp = await fetch(`/api/companion/memory/${encodeURIComponent(memId)}`, { method: "DELETE" });
            if (resp.ok) {
                const data = await resp.json();
                if (compState) {
                    compState.memories = data.memories || [];
                    compState.memories_count = compState.memories.length;
                }
                renderCompanion();
            }
        } catch (_) {}
    };

    window.companionPickAnimal = async function (animal) {
        if (!compState) return;
        compState.settings.animal = animal;
        if (animal !== "random") compState.active_animal = animal;
        renderCompanion();
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ animal, seed: pageSeed, page: detectPageContext() }),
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
                body: JSON.stringify({ render_mode: renderMode, seed: pageSeed, page: detectPageContext() }),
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
        if (roamMode === "docked") {
            basePerchY = 0;
            stageY = 0;
            hopActive = false;
            applyWalkerTransform();
        }
        renderCompanion();
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ roam_mode: roamMode, seed: pageSeed, page: detectPageContext() }),
            });
            if (resp.ok) {
                compState = await resp.json();
                renderCompanion();
            }
        } catch (_) {}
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
                body: JSON.stringify({ minimized, seed: pageSeed, page: detectPageContext() }),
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
            roam_mode: s.roam_mode || "sidebars",
            seed: pageSeed,
            page: detectPageContext(),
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
                bubbleShownAt = performance.now();
                customPetQuip = null;
                nudgeIndex = 0;
                renderCompanion();
                if (controller3d && controller3d.ready && isUsing3D()) {
                    controller3d.playTrick(getActiveAnimal() === "frog" ? "ribbit" : "spin");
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
                body: JSON.stringify({
                    message: msg,
                    history: prevHistory,
                    seed: pageSeed,
                    page: detectPageContext(),
                }),
            });
            if (resp.ok) {
                const data = await resp.json();
                chatHistory.push({
                    role: "assistant",
                    text: data.reply || "...",
                    remembered: data.remembered || null,
                    looked_up: Array.isArray(data.looked_up) && data.looked_up.length ? data.looked_up : null,
                });
                if (data.mood && compState) compState.mood = data.mood;
                if (data.remembered && compState) {
                    compState.memories_count = data.memories_count || (compState.memories_count || 0) + 1;
                    fetch("/api/companion/memory").then((r) => r.ok ? r.json() : null).then((m) => {
                        if (m && compState) {
                            compState.memories = m.memories || [];
                            renderCompanion();
                        }
                    }).catch(() => {});
                }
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
