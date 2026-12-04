(function () {
    "use strict";

    let compState = null;
    let popoverOpen = false;
    let popoverTab = "status"; // "status" | "chat" | "customize"
    let bubbleDismissed = false;
    let nudgeIndex = 0;
    let petIndex = 0;
    let customPetQuip = null;
    let refreshingAi = false;
    let chatSending = false;
    const CHAT_STORAGE_KEY = "companion_chat_history_v1";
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

    const ANIMAL_META = {
        penguin: { emoji: "🐧", label: "Penguin" },
        fox: { emoji: "🦊", label: "Fox" },
        cat: { emoji: "🐱", label: "Cat" },
        shiba: { emoji: "🐶", label: "Shiba" },
        frog: { emoji: "🐸", label: "Frog" },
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
        // happy default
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

        // penguin (default)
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
            document.body.appendChild(root);
        }
        const hasBottomNav = !!document.querySelector(".module-tabs");
        root.classList.toggle("has-bottom-nav", hasBottomNav);
        return root;
    }

    function renderCompanion() {
        if (!compState) return;
        const root = ensureRoot();
        const s = compState.settings || {};
        const st = compState.stats || {};
        const mood = compState.mood || "happy";
        const nudges = compState.nudges || [];
        const activeNudge = nudges.length > 0 ? nudges[nudgeIndex % nudges.length] : null;
        const meta = ANIMAL_META[s.animal] || ANIMAL_META.penguin;

        if (s.minimized && !popoverOpen) {
            root.innerHTML = `
                <button type="button" class="companion-pill-btn" onclick="companionTogglePopover()" title="Open ${escapeHtml(s.name)}">
                    <span>${meta.emoji}</span>
                    <span>${escapeHtml(s.name)}</span>
                    <span>${MOOD_PARTICLES[mood] || "😊"}</span>
                </button>
            `;
            return;
        }

        const bubbleText = customPetQuip || (nudgeIndex === 0 && compState.thought ? compState.thought : (activeNudge && activeNudge.text));
        const showBubble = !popoverOpen && !bubbleDismissed && (s.nudges_enabled !== false || customPetQuip) && bubbleText;

        const bubbleHtml = showBubble ? `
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

        let popoverHtml = "";
        if (popoverOpen) {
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
                ${compState.thought ? `<div style="font-size:0.79rem;color:#e2e8f0;background:rgba(56,189,248,0.08);border:1px solid rgba(56,189,248,0.2);border-radius:0.65rem;padding:0.5rem 0.65rem;">“${escapeHtml(compState.thought)}”</div>` : ""}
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
                    <button type="button" class="comp-btn" onclick="companionPet()">❤️ Pet</button>
                    <button type="button" class="comp-btn" onclick="companionRefreshAi()" ${refreshingAi ? "disabled" : ""}>${refreshingAi ? "..." : "✨ Refresh"}</button>
                    <button type="button" class="comp-btn" onclick="companionSetMinimized(${!s.minimized})">${s.minimized ? "Expand" : "Hide"}</button>
                </div>
            `;

            const quickPrompts = [
                "How's my deficit?",
                "What should I do next?",
                "Am I recovered?",
                "What context do you have?",
            ];
            const chatBody = `
                <div class="comp-chat-log" id="comp-chat-log">
                    ${chatHistory.length === 0 ? `
                        <div class="comp-chat-empty">
                            <div>Ask ${escapeHtml(s.name || "me")} about your calorie deficit, recovery, steps, water, or tasks!</div>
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
                <div class="comp-form-group">
                    <label for="comp-name-inp">Name</label>
                    <input type="text" id="comp-name-inp" value="${escapeHtml(s.name || "Pip")}" maxlength="24">
                </div>
                <div class="comp-form-group">
                    <label for="comp-pers-sel">Personality</label>
                    <select id="comp-pers-sel">
                        <option value="cheerleader" ${s.personality === "cheerleader" ? "selected" : ""}>🌟 Cheerleader (upbeat &amp; encouraging)</option>
                        <option value="sarcastic" ${s.personality === "sarcastic" ? "selected" : ""}>😏 Sarcastic Coach (dry &amp; playful)</option>
                        <option value="zen" ${s.personality === "zen" ? "selected" : ""}>🍃 Zen Buddy (calm &amp; mindful)</option>
                    </select>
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

            popoverHtml = `
                <div class="companion-popover" role="dialog" aria-label="${escapeHtml(s.name)} Companion Card">
                    <div class="companion-pop-head">
                        <div class="companion-pop-title">
                            <span>${meta.emoji} ${escapeHtml(s.name)}</span>
                            <span class="companion-mood-badge">${escapeHtml(compState.mood_label || mood)}</span>
                            ${compState.ai_powered ? `<span class="comp-ai-pill">AI</span>` : ""}
                        </div>
                        <button type="button" class="companion-bubble-close" onclick="companionTogglePopover()" aria-label="Close">✕</button>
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

        const particle = MOOD_PARTICLES[mood] || "";

        const root = ensureRoot();
        root.innerHTML = `
            ${popoverHtml}
            ${bubbleHtml}
            <div class="companion-stage">
                <button type="button" id="companion-avatar-btn" class="companion-avatar-btn mood-${mood}" onclick="companionTogglePopover()" title="${escapeHtml(s.name)} — ${escapeHtml(compState.mood_label || mood)}">
                    ${renderAnimalSvg(s.animal || "penguin", mood)}
                    ${particle ? `<span class="companion-particle">${particle}</span>` : ""}
                    <span class="companion-name-tag">${escapeHtml(s.name || "Pip")}</span>
                </button>
            </div>
        `;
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
            compState = await resp.json();
            renderCompanion();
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
        renderCompanion();
    };

    window.companionSwitchPopTab = function (tab) {
        popoverTab = tab;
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

    window.companionPet = function () {
        const lines = (compState && compState.pet_lines) || ["High-five! ✨"];
        customPetQuip = lines[petIndex % lines.length];
        petIndex += 1;
        popoverOpen = false;
        bubbleDismissed = false;
        renderCompanion();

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
        const payload = {
            animal: (compState && compState.settings && compState.settings.animal) || "penguin",
            name: (document.getElementById("comp-name-inp") || {}).value || "Pip",
            personality: (document.getElementById("comp-pers-sel") || {}).value || "cheerleader",
            deficit_target: Number((document.getElementById("comp-deficit-inp") || {}).value || 500),
            nudges_enabled: !!(document.getElementById("comp-nudges-chk") || {}).checked,
        };
        try {
            const resp = await fetch("/api/companion/settings", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            if (resp.ok) {
                compState = await resp.json();
                popoverTab = "status";
                bubbleDismissed = false;
                customPetQuip = null;
                renderCompanion();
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
