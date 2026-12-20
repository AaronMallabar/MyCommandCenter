/**
 * Nutrition & Calorie Tracking Logic
 */

// Global state for nutrition
window.customFoods = {};
window.currentNutritionLogs = [];
window.editingLogId = null;
window.activeNutritionDate = new Date();

window.parseTimeString = function (str) {
    if (!str || typeof str !== 'string') return null;
    str = str.trim();
    if (!str) return null;

    // 24hr format HH:MM
    const match24 = str.match(/^([0-1]?[0-9]|2[0-3]):([0-5][0-9])$/);
    if (match24) {
        const h = match24[1].padStart(2, '0');
        const m = match24[2];
        return `${h}:${m}`;
    }

    // 12hr format e.g. "8:30 AM", "1:15pm", "12:00pm"
    const match12 = str.match(/^([0-1]?[0-9])(?::([0-5][0-9]))?\s*([ap]\.?m\.?)$/i);
    if (match12) {
        let h = parseInt(match12[1], 10);
        const m = match12[2] ? match12[2].padStart(2, '0') : '00';
        const mer = match12[3].toLowerCase().replace(/\./g, '');
        if (h === 12) {
            h = mer.startsWith('a') ? 0 : 12;
        } else if (mer.startsWith('p')) {
            h += 12;
        }
        return `${h.toString().padStart(2, '0')}:${m}`;
    }

    // Simple format e.g. "8am", "7pm"
    const matchSimple = str.match(/^([0-1]?[0-9])\s*([ap]\.?m\.?)$/i);
    if (matchSimple) {
        let h = parseInt(matchSimple[1], 10);
        const mer = matchSimple[2].toLowerCase().replace(/\./g, '');
        if (h === 12) {
            h = mer.startsWith('a') ? 0 : 12;
        } else if (mer.startsWith('p')) {
            h += 12;
        }
        return `${h.toString().padStart(2, '0')}:00`;
    }

    return str;
};

window.normalizeTimeInput = function (el) {
    if (!el || !el.value) return;
    const val = el.value.trim().toLowerCase();
    if (val === 'now') {
        window.setCurrentTimeInInput();
        return;
    }
    const normalized12 = window.normalizeTo12H(el.value);
    if (normalized12) {
        el.value = normalized12;
        const time24 = window.parseTimeString(normalized12);
        const clockInput = document.getElementById('food-log-time-picker');
        if (clockInput && time24) clockInput.value = time24;
    }
};

window.setCurrentTimeInInput = function () {
    const time12 = window.getEasternTime12H ? window.getEasternTime12H() : '12:00 PM';
    const time24 = window.getEasternTime24H ? window.getEasternTime24H() : '12:00';
    const textInput = document.getElementById('food-log-time');
    const clockInput = document.getElementById('food-log-time-picker');
    if (textInput) textInput.value = time12;
    if (clockInput) clockInput.value = time24;
};

window.onClockPickerChange = function (el) {
    if (!el || !el.value) return;
    const time12 = window.formatTo12H(el.value);
    const textInput = document.getElementById('food-log-time');
    if (textInput) textInput.value = time12;
};

window.setTimeInputMode = function (mode) {
    localStorage.setItem('food_time_input_mode', mode);
    const textWrapper = document.getElementById('time-text-input-wrapper');
    const clockWrapper = document.getElementById('time-clock-input-wrapper');
    const typeBtn = document.getElementById('time-mode-text-btn');
    const clockBtn = document.getElementById('time-mode-clock-btn');
    const textInput = document.getElementById('food-log-time');
    const clockInput = document.getElementById('food-log-time-picker');

    if (mode === 'clock') {
        if (textWrapper) textWrapper.style.display = 'none';
        if (clockWrapper) clockWrapper.style.display = 'flex';
        if (typeBtn) {
            typeBtn.style.background = 'transparent';
            typeBtn.style.color = 'var(--text-secondary)';
        }
        if (clockBtn) {
            clockBtn.style.background = '#10b981';
            clockBtn.style.color = 'white';
        }
        if (textInput && clockInput && textInput.value) {
            const time24 = window.parseTimeString(textInput.value);
            if (time24) clockInput.value = time24;
        }
    } else {
        if (textWrapper) textWrapper.style.display = 'flex';
        if (clockWrapper) clockWrapper.style.display = 'none';
        if (typeBtn) {
            typeBtn.style.background = '#10b981';
            typeBtn.style.color = 'white';
        }
        if (clockBtn) {
            clockBtn.style.background = 'transparent';
            clockBtn.style.color = 'var(--text-secondary)';
        }
        if (clockInput && textInput && clockInput.value) {
            textInput.value = window.formatTo12H(clockInput.value);
        }
        if (textInput) textInput.focus();
    }
};

window.openClockPicker = function () {
    window.setTimeInputMode('clock');
    const clockInput = document.getElementById('food-log-time-picker');
    if (clockInput) {
        try {
            if (typeof clockInput.showPicker === 'function') {
                clockInput.showPicker();
            } else {
                clockInput.focus();
            }
        } catch (e) {
            clockInput.focus();
        }
    }
};

window.shiftNutritionDate = function (dir) {
    const baseDate = window.activeNutritionDate ? new Date(window.activeNutritionDate) : (window.parseLocalDate ? window.parseLocalDate(window.getEasternDateStr()) : new Date());
    baseDate.setDate(baseDate.getDate() + dir);
    const todayStr = window.getEasternDateStr ? window.getEasternDateStr() : window.getLocalDateStr(new Date());
    const today = window.parseLocalDate ? window.parseLocalDate(todayStr) : new Date();
    today.setHours(0, 0, 0, 0);
    const active = new Date(baseDate);
    active.setHours(0, 0, 0, 0);

    window.activeNutritionDate = active > today ? today : active;

    window.updateNutritionDateUI();
    if (window.fetchNutritionData) window.fetchNutritionData();
    window.updateFoodModalDateLabel();
}

window.resetNutritionToToday = function () {
    const todayStr = window.getEasternDateStr ? window.getEasternDateStr() : window.getLocalDateStr(new Date());
    window.activeNutritionDate = window.parseLocalDate ? window.parseLocalDate(todayStr) : new Date();
    window.updateNutritionDateUI();
    if (window.fetchNutritionData) window.fetchNutritionData();
    window.updateFoodModalDateLabel();
}

window.updateNutritionDateUI = function () {
    const display = document.getElementById('nutrition-date-display');
    const todayBtn = document.getElementById('nutrition-today-btn');
    const title = document.getElementById('food-list-title');

    const dateStr = window.getLocalDateStr(window.activeNutritionDate);
    const todayStr = window.getEasternDateStr ? window.getEasternDateStr() : window.getLocalDateStr(new Date());

    if (dateStr === todayStr) {
        if (display) display.textContent = 'Today';
        if (todayBtn) todayBtn.style.display = 'none';
        if (title) title.textContent = "Today's Food";
    } else {
        const options = { month: 'short', day: 'numeric', year: 'numeric' };
        if (display) display.textContent = window.activeNutritionDate.toLocaleDateString('en-US', options);
        if (todayBtn) todayBtn.style.display = 'inline-block';
        if (title) title.textContent = `Food for ${window.activeNutritionDate.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}`;
    }
};

window.updateFoodModalDateLabel = function () {
    const label = document.getElementById('food-modal-date-label');
    if (!label) return;
    const activeDate = window.activeNutritionDate || new Date();
    const dateStr = window.getLocalDateStr(activeDate);
    const todayStr = window.getEasternDateStr ? window.getEasternDateStr() : window.getLocalDateStr(new Date());
    if (dateStr === todayStr) {
        label.textContent = 'Today';
    } else {
        const options = { month: 'short', day: 'numeric', year: 'numeric' };
        label.textContent = activeDate.toLocaleDateString('en-US', options);
    }
};

window.updateNutritionUI = function (logs, metabolicData, aiAnalysis) {
    window.currentNutritionLogs = logs;

    let outtakeTotal = 0;
    let active = 0;
    let resting = 0;

    if (typeof metabolicData === 'object' && metabolicData !== null) {
        outtakeTotal = metabolicData.total || 0;
        active = metabolicData.active || 0;
        resting = metabolicData.resting || 0;
    } else {
        outtakeTotal = Number(metabolicData) || 0;
    }

    const intake = logs.reduce((sum, log) => sum + (log.calories || 0), 0);
    const net = intake - outtakeTotal;

    window.safeSetText('intake-calories', intake.toLocaleString());

    const outtakeEl = document.getElementById('outtake-calories');
    if (outtakeEl) {
        outtakeEl.innerHTML = `
            <div style="line-height: 1;">${outtakeTotal.toLocaleString()}</div>
            <div style="font-size: 0.85rem; color: var(--text-secondary); font-weight: 600; margin-top: 0.4rem; white-space: nowrap; opacity: 0.9;">
                ${active.toLocaleString()} Active + ${resting.toLocaleString()} Passive
            </div>
        `;
    }

    const netEl = document.getElementById('net-calories');
    const netLabel = document.getElementById('net-label');
    const pointer = document.getElementById('balance-pointer');

    if (netEl && pointer) {
        netEl.textContent = (net > 0 ? '+' : '') + Math.abs(net).toLocaleString();
        if (netLabel) netLabel.textContent = net > 0 ? 'Surplus' : 'Deficit (Burned)';

        const maxRange = 5000;
        const clampedNet = Math.max(-maxRange, Math.min(maxRange, net));
        const posPct = ((clampedNet + maxRange) / (maxRange * 2)) * 100;

        pointer.style.left = posPct + '%';

        if (net <= 0) {
            pointer.style.background = '#10b981';
            pointer.style.boxShadow = '0 0 15px rgba(16, 185, 129, 0.8)';
            netEl.style.color = '#10b981';
        } else {
            pointer.style.background = '#f87171';
            pointer.style.boxShadow = '0 0 15px rgba(248, 113, 113, 0.8)';
            netEl.style.color = '#f87171';
        }
    }

    const list = document.getElementById('food-logs-list');
    if (list) {
        if (logs.length === 0) {
            const activeDate = window.activeNutritionDate || new Date();
            const activeDateStr = window.getLocalDateStr(activeDate);
            const todayStr = window.getEasternDateStr ? window.getEasternDateStr() : window.getLocalDateStr(new Date());
            const dateLabel = activeDateStr === todayStr
                ? 'today'
                : activeDate.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
            list.innerHTML = `<div style="text-align: center; color: var(--text-secondary); margin-top: 2rem;">No entries for ${dateLabel}.</div>`;
        } else {
            list.innerHTML = logs.slice().reverse().map(l => `
                <div class="activity-item" style="padding: 1rem; margin-bottom: 0.75rem; background: rgba(255,255,255,0.02); border-radius: 0.75rem; border: 1px solid rgba(255,255,255,0.05); align-items: center; display: flex;">
                    <div style="font-size: 1.2rem; margin-right: 1rem;">${l.calories > 500 ? '🍱' : (l.calories > 200 ? '🥪' : '🍎')}</div>
                    <div style="flex-grow: 1;">
                        <div style="font-weight: 600; font-size: 0.95rem;">${l.name}</div>
                        <div style="font-size: 0.75rem; color: var(--text-secondary);">${window.formatTo12H(l.time)} • ${l.calories} kcal</div>
                    </div>
                    <div style="display: flex; gap: 0.5rem;">
                        <button onclick="window.editAnyMeal(${l.id})" style="background: none; border: none; color: #38bdf8; cursor: pointer; opacity: 0.5; padding: 0.5rem; font-size: 0.8rem;" onmouseover="this.style.opacity=1" onmouseout="this.style.opacity=0.5">Edit</button>
                        <button onclick="window.deleteFoodLog(${l.id})" title="Delete entry" aria-label="Delete entry" style="background: none; border: none; color: #f87171; cursor: pointer; opacity: 0.65; padding: 0.45rem; display: inline-flex; align-items: center; justify-content: center; border-radius: 0.4rem;" onmouseover="this.style.opacity=1; this.style.background='rgba(248,113,113,0.12)'" onmouseout="this.style.opacity=0.65; this.style.background='none'"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path><path d="M10 11v6"></path><path d="M14 11v6"></path><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"></path></svg></button>
                    </div>
                </div>
            `).join('');
        }
    }

    const aiContainer = document.getElementById('nutrition-ai-content');
    if (aiContainer) {
        if (aiAnalysis && aiAnalysis !== "Detailed analysis available on request.") {
            window.safeSetHTML('nutrition-ai-content', aiAnalysis);
        } else {
            aiContainer.innerHTML = `
                <div style="display: flex; flex-direction: column; align-items: flex-start; gap: 0.5rem;">
                    <div style="color: var(--text-secondary); font-size: 0.9rem;">Analysis available on demand.</div>
                    <button onclick="window.refreshNutritionAnalysis()" 
                        style="background: rgba(16, 185, 129, 0.1); border: 1px solid rgba(16, 185, 129, 0.3); color: #10b981; padding: 0.5rem 1rem; border-radius: 0.5rem; cursor: pointer; font-size: 0.85rem; font-weight: 600; transition: all 0.2s;"
                        onmouseover="this.style.background='rgba(16, 185, 129, 0.2)'"
                        onmouseout="this.style.background='rgba(16, 185, 129, 0.1)'">
                        ✨ Analyze with AI
                    </button>
                </div>
            `;
        }
    }
}

window.refreshNutritionAnalysis = async function () {
    const container = document.getElementById('nutrition-ai-content');
    if (container) {
        container.innerHTML = `
            <div style="display: flex; align-items: center; gap: 0.5rem; color: var(--text-secondary);">
                <div class="loading" style="width: 16px; height: 16px;"></div>
                <span>Analyzing nutrition...</span>
            </div>
        `;
    }

    try {
        const dateStr = window.getLocalDateStr(window.activeNutritionDate);
        const res = await fetch(`/api/nutrition/analysis?date=${dateStr}`);
        if (res.ok) {
            const data = await res.json();
            window.safeSetHTML('nutrition-ai-content', data.analysis);
        }
    } catch (err) {
        console.error("Analysis error:", err);
        if (container) container.textContent = "Analysis failed. Please try again.";
    }
}

window.openFoodModal = function (mode) {
    const modal = document.getElementById('foodModal');
    if (modal) {
        modal.classList.add('active');

        // Set to current Eastern Time in 12-hour format if not already editing a meal
        if (!window.editingLogId) {
            window.setCurrentTimeInInput();
        }

        // Restore preferred time input mode (text vs clock)
        const timeMode = localStorage.getItem('food_time_input_mode') || 'text';
        window.setTimeInputMode(timeMode);

        window.updateFoodModalDateLabel();

        const targetMode = mode || localStorage.getItem('preferred_food_entry_mode') || 'ai';
        window.switchFoodModalMode(targetMode);
    }
};

window.switchFoodModalMode = function (mode) {
    localStorage.setItem('preferred_food_entry_mode', mode);

    const aiBtn = document.getElementById('food-mode-ai-btn');
    const manualBtn = document.getElementById('food-mode-manual-btn');
    const titleEl = document.getElementById('food-modal-title');
    const chatView = document.getElementById('food-chat-view');
    const customForm = document.getElementById('custom-food-form');

    if (mode === 'manual') {
        if (aiBtn) {
            aiBtn.style.background = 'transparent';
            aiBtn.style.color = 'var(--text-secondary)';
        }
        if (manualBtn) {
            manualBtn.style.background = '#10b981';
            manualBtn.style.color = 'white';
        }
        if (titleEl) titleEl.textContent = 'Manual Food Log';

        window.openManualTableDirectly();
    } else {
        if (aiBtn) {
            aiBtn.style.background = '#10b981';
            aiBtn.style.color = 'white';
        }
        if (manualBtn) {
            manualBtn.style.background = 'transparent';
            manualBtn.style.color = 'var(--text-secondary)';
        }
        if (titleEl) titleEl.textContent = 'Conversational Nutrition';

        if (chatView) chatView.style.display = 'flex';
        if (customForm) customForm.style.display = 'none';

        const searchInput = document.getElementById('food-chat-input');
        if (searchInput) searchInput.focus();
    }
};

window.openManualTableDirectly = function () {
    const chatView = document.getElementById('food-chat-view');
    const customForm = document.getElementById('custom-food-form');
    if (chatView) chatView.style.display = 'none';
    if (customForm) customForm.style.display = 'flex';

    window.toggleAIAssistant(false);

    // If opening manual entry directly (not editing an existing log), clear and reset form every time
    if (!window.editingLogId) {
        window.clearManualFoodForm();
    } else {
        const mealNameInput = document.getElementById('custom-name');
        if (mealNameInput && !mealNameInput.value) {
            mealNameInput.focus();
        } else {
            const firstItem = document.querySelector('.ingredient-row .ing-name');
            if (firstItem) firstItem.focus();
        }
    }
};

window.clearManualFoodForm = function () {
    const nameInput = document.getElementById('custom-name');
    if (nameInput) nameInput.value = '';
    const catInput = document.getElementById('custom-category');
    if (catInput) {
        const hour = window.getEasternHour ? window.getEasternHour() : new Date().getHours();
        if (hour < 11) catInput.value = 'Breakfast';
        else if (hour < 15) catInput.value = 'Lunch';
        else if (hour < 21) catInput.value = 'Dinner';
        else catInput.value = 'Snack';
    }
    window.editingLogId = null;

    const saveBtn = document.getElementById('btn-save-custom-food');
    if (saveBtn) saveBtn.textContent = 'Log Food';
    const titleEl = document.getElementById('food-modal-title');
    if (titleEl) titleEl.textContent = 'Manual Food Log';

    const list = document.getElementById('ingredient-list');
    if (list) {
        list.innerHTML = '';
        ingredientIndex = 0;
        window.addIngredientRow({
            name: '',
            qty: 1,
            unit: 'serving',
            calories: 0,
            protein_g: 0,
            carbs_g: 0,
            fat_g: 0,
            sugar_g: 0,
            caffeine_mg: 0,
            cholesterol_mg: 0
        });
        window.updateNutrientSummary();
    }
    if (nameInput) nameInput.focus();
};

window.closeFoodModal = function () {
    const modal = document.getElementById('foodModal');
    if (modal) modal.classList.remove('active');
    document.body.style.overflow = '';
    window.editingLogId = null;
    const saveBtn = document.getElementById('btn-save-custom-food');
    if (saveBtn) saveBtn.textContent = 'Log Food';
    const titleEl = document.getElementById('food-modal-title');
    if (titleEl) titleEl.textContent = 'Log Food';

    const chatInput = document.getElementById('food-chat-input');
    if (chatInput) chatInput.value = '';
    const searchResults = document.getElementById('food-chat-search-results');
    if (searchResults) searchResults.style.display = 'none';
    if (window.clearFoodImage) window.clearFoodImage();

    // Reset manual form fields so next open starts completely fresh
    if (window.clearManualFoodForm) window.clearManualFoodForm();
};

window.onFoodSearchInput = function () {
    const input = document.getElementById('food-chat-input');
    const query = input.value.toLowerCase();
    const results = document.getElementById('food-chat-search-results');

    if (!query || query.length < 2) {
        results.style.display = 'none';
        return;
    }

    const matches = Object.keys(window.customFoods).filter(f => f.toLowerCase().includes(query));

    if (matches.length > 0) {
        results.innerHTML = matches.map(m => `
            <div style="padding: 0.75rem 1rem; border-bottom: 1px solid rgba(255,255,255,0.05); display: flex; justify-content: space-between; align-items: center; transition: background 0.2s; cursor: pointer;" 
                onmouseover="this.style.background='rgba(56, 189, 248, 0.1)'" onmouseout="this.style.background='transparent'"
                onclick="window.selectFood('${m.replace(/'/g, "\\'")}')">
                <div style="flex-grow: 1;">
                    <div style="font-weight: 600; font-size: 0.9rem;">${m}</div>
                    <div style="font-size: 0.7rem; color: #10b981;">${window.customFoods[m].calories} kcal • Saved in Library</div>
                </div>
                <div style="font-size: 0.6rem; color: var(--text-secondary); text-transform: uppercase;">Select</div>
            </div>
        `).join('');
        results.style.display = 'block';
    } else {
        results.style.display = 'none';
    }
}

window.selectFood = function (name) {
    document.getElementById('food-chat-input').value = name;
    document.getElementById('food-chat-search-results').style.display = 'none';

    if (window.customFoods[name]) {
        window.editLibraryItem(name);
    } else {
        window.sendFoodChat();
    }
}

window.submitFoodLog = async function () {
    const name = document.getElementById('food-search-input').value;
    if (!name) return;

    const btn = document.getElementById('btn-log-food');
    const originalText = btn.textContent;
    btn.textContent = "AI Analyzing...";
    btn.disabled = true;

    try {
        const res = await fetch(`/api/nutrition/log?dry_run=true`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: name })
        });

        if (res.ok) {
            const estimates = await res.json();
            if (estimates.length > 0) {
                const data = estimates[0];
                window.showCustomFoodForm();
                document.getElementById('custom-name').value = data.name;

                const list = document.getElementById('ingredient-list');
                list.innerHTML = '';
                window.addIngredientRow({
                    name: data.name,
                    qty: 1,
                    unit: 'serving',
                    calories: data.calories,
                    cholesterol_mg: data.cholesterol_mg || 0,
                    protein_g: data.protein_g || 0,
                    carbs_g: data.carbs_g || 0,
                    fat_g: data.fat_g || 0
                });
                window.updateNutrientSummary();
                document.getElementById('food-search-input').value = '';
            } else {
                window.openManualFormFallback(name);
            }
        } else {
            window.openManualFormFallback(name);
        }
    } catch (err) {
        console.error("Log food error:", err);
        window.openManualFormFallback(name);
    } finally {
        btn.textContent = originalText;
        btn.disabled = false;
    }
}

window.editAnyMeal = async function (logId) {
    const log = window.currentNutritionLogs.find(l => String(l.id) === String(logId));
    if (!log) {
        console.warn("Food log not found for ID:", logId);
        return;
    }

    window.editingLogId = log.id;

    // 1. Open the food modal in manual mode
    window.openFoodModal('manual');
    window.showCustomFoodForm();

    // 2. Populate Meal Name
    const nameInput = document.getElementById('custom-name');
    if (nameInput) nameInput.value = log.name || '';

    // 3. Populate Category
    const catInput = document.getElementById('custom-category');
    if (catInput) {
        const cat = log.category || 'Meal';
        let found = false;
        for (let i = 0; i < catInput.options.length; i++) {
            if (catInput.options[i].value.toLowerCase() === cat.toLowerCase()) {
                catInput.selectedIndex = i;
                found = true;
                break;
            }
        }
        if (!found) {
            catInput.value = 'Meal';
        }
    }

    // 4. Populate Time
    if (log.time) {
        const time12 = window.formatTo12H(log.time);
        const time24 = window.parseTimeString(log.time) || log.time;
        const textInput = document.getElementById('food-log-time');
        const clockInput = document.getElementById('food-log-time-picker');
        if (textInput) textInput.value = time12;
        if (clockInput) clockInput.value = time24;
    }

    // 5. Populate Date if present and differs from activeNutritionDate
    if (log.date) {
        const activeStr = window.getLocalDateStr(window.activeNutritionDate || new Date());
        if (activeStr !== log.date) {
            window.activeNutritionDate = new Date(log.date + 'T12:00:00');
            if (window.updateNutritionDateUI) window.updateNutritionDateUI();
            if (window.updateFoodModalDateLabel) window.updateFoodModalDateLabel();
        }
    }

    // 6. Populate Ingredients / items breakdown table
    const list = document.getElementById('ingredient-list');
    if (list) {
        list.innerHTML = '';
        ingredientIndex = 0;

        let rowsToLoad = [];
        if (Array.isArray(log.ingredients) && log.ingredients.length > 0) {
            rowsToLoad = log.ingredients;
        } else if (window.customFoods && window.customFoods[log.name] && Array.isArray(window.customFoods[log.name].ingredients) && window.customFoods[log.name].ingredients.length > 0) {
            rowsToLoad = window.customFoods[log.name].ingredients;
        } else {
            rowsToLoad = [{
                name: log.name,
                qty: log.qty || 1,
                unit: log.unit || 'serving',
                calories: log.calories ?? 0,
                protein_g: log.protein_g ?? 0,
                carbs_g: log.carbs_g ?? 0,
                fat_g: log.fat_g ?? 0,
                sugar_g: log.sugar_g ?? 0,
                caffeine_mg: log.caffeine_mg ?? 0,
                cholesterol_mg: log.cholesterol_mg ?? 0
            }];
        }

        rowsToLoad.forEach(item => {
            if (typeof item === 'string') {
                window.addIngredientRow({
                    name: item.replace(/^-\s*/, '').trim(),
                    qty: 1,
                    unit: 'serving',
                    calories: 0,
                    protein_g: 0,
                    carbs_g: 0,
                    fat_g: 0,
                    sugar_g: 0,
                    caffeine_mg: 0,
                    cholesterol_mg: 0
                });
            } else if (item && typeof item === 'object') {
                window.addIngredientRow(item);
            }
        });

        window.updateNutrientSummary();
    }

    // 7. Update UI elements for edit state
    const titleEl = document.getElementById('food-modal-title');
    if (titleEl) titleEl.textContent = 'Edit Food Log';
    const saveBtn = document.getElementById('btn-save-custom-food');
    if (saveBtn) saveBtn.textContent = 'Update Food';
};

window.deleteFoodLog = async function (id) {
    if (!confirm("Remove this entry?")) return;
    try {
        await fetch('/api/nutrition/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: id })
        });
        if (window.fetchNutritionData) window.fetchNutritionData();
    } catch (err) { console.error("Delete log error:", err); }
}

let ingredientIndex = 0;

// --- Conversational & Image Logic ---
let currentFoodImageBase64 = null;

window.onFoodImageSelect = function (input) {
    if (input.files && input.files[0]) {
        const reader = new FileReader();
        reader.onload = function (e) {
            currentFoodImageBase64 = e.target.result;
            document.getElementById('food-image-preview').src = currentFoodImageBase64;
            document.getElementById('image-preview-container').style.display = 'block';
        };
        reader.readAsDataURL(input.files[0]);
    }
}

window.clearFoodImage = function () {
    currentFoodImageBase64 = null;
    document.getElementById('food-image-input').value = '';
    document.getElementById('image-preview-container').style.display = 'none';
}

window.addChatMessage = function (role, text) {
    const history = document.getElementById('food-chat-history');
    if (!history) return;
    const div = document.createElement('div');
    div.className = `chat-bubble ${role}`;
    div.innerHTML = window.parseMarkdown(text);
    history.appendChild(div);
    history.scrollTop = history.scrollHeight;
}

window.openManualFormFallback = function (itemName = '') {
    window.showCustomFoodForm();
    const nameEl = document.getElementById('custom-name');
    if (nameEl && itemName) nameEl.value = itemName;

    const list = document.getElementById('ingredient-list');
    if (list) {
        list.innerHTML = '';
        ingredientIndex = 0;
        window.addIngredientRow({
            name: itemName || 'Meal Item',
            qty: 1,
            unit: 'serving',
            calories: 0,
            protein_g: 0,
            carbs_g: 0,
            fat_g: 0,
            sugar_g: 0,
            cholesterol_mg: 0,
            caffeine_mg: 0
        });
        window.updateNutrientSummary();
    }

    const toastContainer = document.getElementById('coach-toast-container');
    if (toastContainer) {
        const toast = document.createElement('div');
        toast.className = 'coach-toast';
        toast.style.background = 'rgba(56, 189, 248, 0.9)';
        toast.innerHTML = `<div style="font-size: 0.85rem; font-weight: 600; color: white;">⚡ AI estimation unavailable — opened manual log form for "${itemName || 'Item'}".</div>`;
        toastContainer.appendChild(toast);
        setTimeout(() => { if (toast.parentNode) toast.remove(); }, 4000);
    }
};

window.sendFoodChat = async function () {
    const input = document.getElementById('food-chat-input');
    const text = input ? input.value.trim() : '';
    if (!text && !currentFoodImageBase64) return;

    const btn = document.getElementById('btn-send-chat');
    const originalText = btn ? btn.textContent : 'Analyze';
    if (btn) {
        btn.textContent = '...';
        btn.disabled = true;
    }

    try {
        const rawTime = document.getElementById('food-log-time')?.value;
        const timeStr = window.parseTimeString(rawTime) || rawTime;

        const payload = {
            text: text,
            image: currentFoodImageBase64,
            date: window.getLocalDateStr(window.activeNutritionDate),
            time: timeStr
        };

        const res = await fetch('/api/nutrition/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        if (!res.ok) {
            throw new Error(`Server returned status ${res.status}`);
        }

        const data = await res.json();

        if (data.error) {
            throw new Error(data.error);
        }

        if (data.extracted_time) {
            const time12 = window.formatTo12H(data.extracted_time);
            const time24 = window.parseTimeString(data.extracted_time) || data.extracted_time;
            const timeInput = document.getElementById('food-log-time');
            const pickerInput = document.getElementById('food-log-time-picker');
            if (timeInput) timeInput.value = time12;
            if (pickerInput) pickerInput.value = time24;
        }

        if (data.items && data.items.length > 0) {
            window.showCustomFoodForm();
            if (data.meal_name) document.getElementById('custom-name').value = data.meal_name;

            const list = document.getElementById('ingredient-list');
            list.innerHTML = '';
            ingredientIndex = 0;

            data.items.forEach(item => {
                window.addIngredientRow(item);
            });
            window.updateNutrientSummary();

            // Update Sidebar
            window.updateAISidebar(data);

            // Auto-open AI assistant if things are uncertain
            if (data.confidence_score < 80) {
                window.toggleAIAssistant(true);
            }
        } else {
            window.openManualFormFallback(text);
        }

        window.clearFoodImage();
        if (input) input.value = '';

    } catch (err) {
        console.warn("AI Chat error, opening manual log form:", err);
        window.openManualFormFallback(text);
        window.clearFoodImage();
        if (input) input.value = '';
    } finally {
        if (btn) {
            btn.textContent = originalText;
            btn.disabled = false;
        }
    }
}

window.sendClarification = async function () {
    const input = document.getElementById('clarify-input');
    const text = input.value.trim();
    if (!text) return;

    // Add user message to small chat
    window.addClarifyMessage('user', text);
    input.value = '';

    // Get current state
    const rows = document.querySelectorAll('.ingredient-row');
    const currentItems = Array.from(rows).map(row => ({
        name: row.querySelector('.ing-name').value,
        qty: row.querySelector('.ing-qty').value,
        unit: row.querySelector('.ing-unit').value,
        calories: row.querySelector('.ing-cal').value,
        protein_g: row.querySelector('.ing-pro').value,
        carbs_g: row.querySelector('.ing-carb').value,
        fat_g: row.querySelector('.ing-fat').value,
        sugar_g: row.querySelector('.ing-sugar').value,
        caffeine_mg: row.querySelector('.ing-caffeine').value,
        cholesterol_mg: row.querySelector('.ing-chol').value
    }));

    try {
        const res = await fetch('/api/nutrition/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                text: text,
                current_items: currentItems,
                date: window.getLocalDateStr(window.activeNutritionDate)
            })
        });

        const data = await res.json();

        // Update items table
        if (data.items && data.items.length > 0) {
            const list = document.getElementById('ingredient-list');
            list.innerHTML = '';
            ingredientIndex = 0;
            data.items.forEach(item => window.addIngredientRow(item));
            window.updateNutrientSummary();
        }

        // Update Sidebar
        window.updateAISidebar(data);

    } catch (err) {
        console.error("Clarification error:", err);
    }
}

window.updateAISidebar = function (data) {
    // Confidence Score
    const score = data.confidence_score || 0;
    const valEl = document.getElementById('confidence-value');
    const badgeEl = document.getElementById('confidence-badge');
    const barEl = document.getElementById('confidence-bar-fill');

    if (valEl) valEl.textContent = score + '%';
    if (badgeEl) badgeEl.textContent = score + '%';
    if (barEl) barEl.style.width = score + '%';

    // Health Tip
    const tipEl = document.getElementById('health-tip-content');
    if (tipEl && data.health_tip) {
        tipEl.textContent = data.health_tip;
    }

    // Clarifying Question
    if (data.clarifying_questions && data.clarifying_questions.length > 0) {
        data.clarifying_questions.forEach(q => window.addClarifyMessage('ai', q));
    } else if (data.reply) {
        window.addClarifyMessage('ai', data.reply);
    }
}

window.toggleAIAssistant = function (forceState = null) {
    const sidebar = document.querySelector('.insight-sidebar');
    const toggleBtn = document.getElementById('btn-toggle-ai');
    if (!sidebar) return;

    const isVisible = sidebar.style.display === 'flex';
    const nextState = forceState !== null ? forceState : !isVisible;

    sidebar.style.display = nextState ? 'flex' : 'none';

    if (toggleBtn) {
        if (nextState) {
            toggleBtn.style.background = '#10b981';
            toggleBtn.style.color = 'white';
        } else {
            toggleBtn.style.background = 'rgba(16, 185, 129, 0.1)';
            toggleBtn.style.color = '#10b981';
        }
    }
}

window.addClarifyMessage = function (role, text) {
    const history = document.getElementById('clarify-history');
    if (!history) return;
    const div = document.createElement('div');
    div.className = `clarify-bubble ${role}`;
    div.textContent = text;
    history.appendChild(div);
    history.scrollTop = history.scrollHeight;
}

window.showCustomFoodForm = function () {
    const chatView = document.getElementById('food-chat-view');
    const customForm = document.getElementById('custom-food-form');
    if (chatView) chatView.style.display = 'none';
    if (customForm) customForm.style.display = 'flex';

    const aiBtn = document.getElementById('food-mode-ai-btn');
    const manualBtn = document.getElementById('food-mode-manual-btn');
    const titleEl = document.getElementById('food-modal-title');
    if (aiBtn) {
        aiBtn.style.background = 'transparent';
        aiBtn.style.color = 'var(--text-secondary)';
    }
    if (manualBtn) {
        manualBtn.style.background = '#10b981';
        manualBtn.style.color = 'white';
    }
    if (titleEl) titleEl.textContent = 'Meal Breakdown & Review';

    // Reset AI Sidebar
    const history = document.getElementById('clarify-history');
    if (history) history.innerHTML = '<div class="clarify-bubble ai">Tell me a bit more about the meal to improve the accuracy of my estimation!</div>';

    const confidenceVal = document.getElementById('confidence-value');
    const confidenceBar = document.getElementById('confidence-bar-fill');
    const confidenceBadge = document.getElementById('confidence-badge');
    if (confidenceVal) confidenceVal.textContent = '0%';
    if (confidenceBar) confidenceBar.style.width = '0%';
    if (confidenceBadge) confidenceBadge.textContent = '0%';

    const healthTip = document.getElementById('health-tip-content');
    if (healthTip) healthTip.textContent = 'Waiting for details to provide a personalized health tip...';

    window.toggleAIAssistant(false);
};

window.hideCustomFoodForm = function () {
    window.switchFoodModalMode('ai');
};

window.estimateAllIngredients = async function () {
    const rows = document.querySelectorAll('.ingredient-row');
    if (rows.length === 0) return;

    const btn = document.getElementById('btn-ai-scan-detailed');
    const originalText = btn.textContent;
    btn.textContent = 'AI Scanning...';
    btn.disabled = true;

    const ingredients = Array.from(rows).map(row => ({
        name: row.querySelector('.ing-name').value,
        qty: row.querySelector('.ing-qty').value,
        unit: row.querySelector('.ing-unit').value
    }));

    try {
        const res = await fetch('/api/nutrition/estimate_ingredients', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ingredients })
        });

        if (res.ok) {
            const estimates = await res.json();
            rows.forEach((row, i) => {
                if (estimates[i]) {
                    row.querySelector('.ing-cal').value = estimates[i].calories || 0;
                    row.querySelector('.ing-chol').value = estimates[i].cholesterol_mg || 0;
                    row.querySelector('.ing-pro').value = estimates[i].protein_g || 0;
                    row.querySelector('.ing-carb').value = estimates[i].carbs_g || 0;
                    row.querySelector('.ing-sugar').value = estimates[i].sugar_g || 0;
                    row.querySelector('.ing-fat').value = estimates[i].fat_g || 0;
                    row.querySelector('.ing-caffeine').value = estimates[i].caffeine_mg || 0;
                }
            });
            window.updateNutrientSummary();
        }
    } catch (err) { console.error(err); }
    finally {
        btn.textContent = '✨ Scan Complete';
        setTimeout(() => btn.textContent = originalText, 2000);
        btn.disabled = false;
    }
}

window.addIngredientRow = function (data = null) {
    const list = document.getElementById('ingredient-list');
    if (!list) return;
    const rowId = `ing-row-${ingredientIndex++}`;
    const div = document.createElement('div');
    div.id = rowId;
    div.className = 'ingredient-row ingredient-grid';
    div.style.cssText = 'background: rgba(255,255,255,0.02); padding: 0.5rem; border-radius: 0.5rem;';

    const units = ['serving', 'package', 'container', 'oz', 'grams', 'cups', 'tbsp', 'slices', 'piece', 'pieces', 'bowl', 'plate'];
    const currentUnit = (data?.unit || 'serving').toLowerCase();
    if (currentUnit && !units.includes(currentUnit)) {
        units.push(currentUnit);
    }
    const unitOptions = units.map(u => `<option value="${u}" ${currentUnit === u ? 'selected' : ''}>${u.charAt(0).toUpperCase() + u.slice(1)}</option>`).join('');

    div.innerHTML = `
        <div data-label="Ingredient" style="min-width: 0;">
            <input type="text" class="ing-name" placeholder="Ingredients" value="${data?.name || ''}" 
                style="width: 100%; height: 32px; background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.1); color: white; border-radius: 0.4rem; padding: 0 0.5rem; font-size: 0.85rem;"
                aria-label="Ingredients">
        </div>
        <div data-label="Qty">
            <input type="number" step="any" class="ing-qty" placeholder="Qty" value="${data?.qty ?? 1}" 
                onfocus="this.select()"
                oninput="window.onQtyChange(this)"
                style="width: 100%; height: 32px; background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.1); color: white; border-radius: 0.4rem; padding: 0 0.4rem; font-size: 0.85rem;"
                aria-label="Quantity">
        </div>
        <div data-label="Unit">
            <select class="ing-unit" onchange="window.updateNutrientSummary()" 
                style="width: 100%; height: 32px; background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.1); color: white; border-radius: 0.4rem; font-size: 0.8rem;"
                aria-label="Unit">
                ${unitOptions}
            </select>
        </div>
        <div data-label="Pro (g)">
            <input type="number" step="any" class="ing-pro" placeholder="P" value="${data?.protein_g ?? 0}" 
                onfocus="this.select()" oninput="window.updateNutrientSummary()"
                style="width: 100%; height: 32px; background: rgba(244, 114, 182, 0.05); border: 1px solid rgba(244, 114, 182, 0.2); color: #f472b6; border-radius: 0.4rem; padding: 0 0.3rem; font-size: 0.8rem; font-weight: 700;"
                aria-label="Protein (g)">
        </div>
        <div data-label="Carb (g)">
            <input type="number" step="any" class="ing-carb" placeholder="C" value="${data?.carbs_g ?? 0}" 
                onfocus="this.select()" oninput="window.updateNutrientSummary()"
                style="width: 100%; height: 32px; background: rgba(234, 179, 8, 0.05); border: 1px solid rgba(234, 179, 8, 0.2); color: #eab308; border-radius: 0.4rem; padding: 0 0.3rem; font-size: 0.8rem; font-weight: 700;"
                aria-label="Carbs (g)">
        </div>
        <div data-label="Fat (g)">
            <input type="number" step="any" class="ing-fat" placeholder="F" value="${data?.fat_g ?? 0}" 
                onfocus="this.select()" oninput="window.updateNutrientSummary()"
                style="width: 100%; height: 32px; background: rgba(249, 115, 22, 0.05); border: 1px solid rgba(249, 115, 22, 0.2); color: #f97316; border-radius: 0.4rem; padding: 0 0.3rem; font-size: 0.8rem; font-weight: 700;"
                aria-label="Fat (g)">
        </div>
        <div data-label="Sug (g)">
            <input type="number" step="any" class="ing-sugar" placeholder="S" value="${data?.sugar_g ?? 0}" 
                onfocus="this.select()" oninput="window.updateNutrientSummary()"
                style="width: 100%; height: 32px; background: rgba(96, 165, 250, 0.05); border: 1px solid rgba(96, 165, 250, 0.2); color: #60a5fa; border-radius: 0.4rem; padding: 0 0.3rem; font-size: 0.8rem; font-weight: 700;"
                aria-label="Sugar (g)">
        </div>
        <div data-label="Caf (mg)">
            <input type="number" step="any" class="ing-caffeine" placeholder="Caf" value="${data?.caffeine_mg ?? 0}" 
                onfocus="this.select()" oninput="window.updateNutrientSummary()"
                style="width: 100%; height: 32px; background: rgba(167, 139, 250, 0.05); border: 1px solid rgba(167, 139, 250, 0.2); color: #a78bfa; border-radius: 0.4rem; padding: 0 0.3rem; font-size: 0.8rem; font-weight: 700;"
                aria-label="Caffeine (mg)">
        </div>
        <div data-label="Chol (mg)">
            <input type="number" step="any" class="ing-chol" placeholder="Chol" value="${data?.cholesterol_mg ?? 0}" 
                onfocus="this.select()" oninput="window.updateNutrientSummary()"
                style="width: 100%; height: 32px; background: rgba(251, 146, 60, 0.05); border: 1px solid rgba(251, 146, 60, 0.2); color: #fb923c; border-radius: 0.4rem; padding: 0 0.3rem; font-size: 0.8rem; font-weight: 700;"
                aria-label="Cholesterol (mg)">
        </div>
        <div data-label="Kcal">
            <input type="number" step="any" class="ing-cal" placeholder="kcal" value="${data?.calories ?? 0}" 
                onfocus="this.select()"
                oninput="window.updateNutrientSummary()"
                data-base-qty="${data?.qty || 1}"
                style="width: 100%; height: 32px; background: rgba(16, 185, 129, 0.1); border: 1px solid rgba(16, 185, 129, 0.3); color: #10b981; border-radius: 0.4rem; padding: 0 0.4rem; font-size: 0.8rem; font-weight: 800;"
                aria-label="Calories (kcal)">
        </div>
        <button type="button" onclick="document.getElementById('${rowId}').remove(); window.updateNutrientSummary();" 
            style="background:none; border:none; color:#f87171; cursor:pointer; padding: 0.25rem; display: inline-flex; align-items: center; justify-content: center; border-radius: 0.35rem;" title="Remove row" aria-label="Remove row"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg></button>
    `;
    list.appendChild(div);
};

window.onQtyChange = function (input) {
    const row = input.closest('.ingredient-row');
    const calInput = row.querySelector('.ing-cal');
    const newQty = parseFloat(input.value) || 0;
    const baseQty = parseFloat(calInput.getAttribute('data-base-qty')) || 1;

    if (newQty > 0 && baseQty > 0 && newQty !== baseQty) {
        const ratio = newQty / baseQty;

        const inputs = [
            { cls: '.ing-cal', precision: 0 },
            { cls: '.ing-pro', precision: 0 },
            { cls: '.ing-carb', precision: 0 },
            { cls: '.ing-fat', precision: 0 },
            { cls: '.ing-sugar', precision: 0 },
            { cls: '.ing-chol', precision: 0 },
            { cls: '.ing-caffeine', precision: 0 }
        ];

        inputs.forEach(item => {
            const inputEl = row.querySelector(item.cls);
            if (inputEl) {
                const val = parseFloat(inputEl.value) || 0;
                inputEl.value = Math.round(val * ratio);
            }
        });

        calInput.setAttribute('data-base-qty', newQty);
    }
    window.updateNutrientSummary();
};

window.updateNutrientSummary = function () {
    let totals = { cal: 0, chol: 0, pro: 0, carb: 0, sugar: 0, fat: 0, caffeine: 0 };
    document.querySelectorAll('.ingredient-row').forEach(row => {
        totals.cal += parseInt(row.querySelector('.ing-cal')?.value) || 0;
        totals.chol += parseInt(row.querySelector('.ing-chol')?.value) || 0;
        totals.pro += parseInt(row.querySelector('.ing-pro')?.value) || 0;
        totals.carb += parseInt(row.querySelector('.ing-carb')?.value) || 0;
        totals.sugar += parseInt(row.querySelector('.ing-sugar')?.value) || 0;
        totals.fat += parseInt(row.querySelector('.ing-fat')?.value) || 0;
        totals.caffeine += parseInt(row.querySelector('.ing-caffeine')?.value) || 0;
    });

    window.safeSetText('summary-cal', totals.cal);
    window.safeSetText('summary-pro', totals.pro + 'g');
    window.safeSetText('summary-carb', totals.carb + 'g');
    window.safeSetText('summary-fat', totals.fat + 'g');
    window.safeSetText('summary-chol', totals.chol + 'mg');
    window.safeSetText('summary-sugar', totals.sugar + 'g');
    window.safeSetText('summary-caffeine', totals.caffeine + 'mg');
};

window.saveCustomFood = async function (alsoLog = true) {
    let name = document.getElementById('custom-name')?.value?.trim();
    const category = document.getElementById('custom-category')?.value || 'Meal';

    const rows = document.querySelectorAll('.ingredient-row');
    if (rows.length === 0) {
        return alert("Please add at least one food item.");
    }

    // Fallback: If user/agent didn't enter a meal name, default to the first item's name
    const firstIngName = rows[0]?.querySelector('.ing-name')?.value?.trim();
    if (!name && firstIngName) {
        name = firstIngName;
        const nameInput = document.getElementById('custom-name');
        if (nameInput) nameInput.value = name;
    }

    if (!name) return alert("Please enter a name for this meal or food item.");

    const ingredients = [];
    let totalCal = 0, totalChol = 0, totalPro = 0, totalCarb = 0, totalSugar = 0, totalFat = 0, totalCaffeine = 0;

    rows.forEach(row => {
        let cal = parseInt(row.querySelector('.ing-cal')?.value) || 0;
        const cholVal = parseInt(row.querySelector('.ing-chol')?.value) || 0;
        const pro = parseInt(row.querySelector('.ing-pro')?.value) || 0;
        const carb = parseInt(row.querySelector('.ing-carb')?.value) || 0;
        const sugar = parseInt(row.querySelector('.ing-sugar')?.value) || 0;
        const fat = parseInt(row.querySelector('.ing-fat')?.value) || 0;
        const caffeine = parseInt(row.querySelector('.ing-caffeine')?.value) || 0;

        // Auto-calculate calories if 0 but macronutrients were specified
        if (cal === 0 && (pro > 0 || carb > 0 || fat > 0)) {
            cal = Math.round(pro * 4 + carb * 4 + fat * 9);
            const calInput = row.querySelector('.ing-cal');
            if (calInput) calInput.value = cal;
        }

        const ingName = row.querySelector('.ing-name')?.value?.trim() || name;

        ingredients.push({
            name: ingName,
            qty: parseFloat(row.querySelector('.ing-qty')?.value) || 1,
            unit: row.querySelector('.ing-unit')?.value || 'serving',
            calories: cal,
            cholesterol_mg: cholVal,
            protein_g: pro,
            carbs_g: carb,
            sugar_g: sugar,
            fat_g: fat,
            caffeine_mg: caffeine
        });
        totalCal += cal;
        totalChol += cholVal;
        totalPro += pro;
        totalCarb += carb;
        totalSugar += sugar;
        totalFat += fat;
        totalCaffeine += caffeine;
    });

    try {
        if (!window.editingLogId) {
            // Try saving to library (silent if fails)
            try {
                await fetch('/api/nutrition/custom_foods', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name, category, ingredients,
                        calories: totalCal, cholesterol_mg: totalChol,
                        protein_g: totalPro, carbs_g: totalCarb,
                        sugar_g: totalSugar, fat_g: totalFat, caffeine_mg: totalCaffeine
                    })
                });
            } catch (libErr) {
                console.warn("Could not save to custom food library:", libErr);
            }
        }

        if (window.editingLogId) {
            await fetch('/api/nutrition/delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id: window.editingLogId })
            });
        }

        if (alsoLog || window.editingLogId) {
            const rawTime = document.getElementById('food-log-time')?.value || document.getElementById('food-log-time-picker')?.value;
            const timeStr = window.parseTimeString(rawTime) || rawTime || window.getEasternTime24H();
            const dateStr = window.getLocalDateStr(window.activeNutritionDate);
            const logRes = await fetch('/api/nutrition/log', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name: name,
                    date: dateStr,
                    time: timeStr,
                    calories: totalCal,
                    cholesterol_mg: totalChol,
                    protein_g: totalPro,
                    carbs_g: totalCarb,
                    sugar_g: totalSugar,
                    fat_g: totalFat,
                    caffeine_mg: totalCaffeine,
                    category: category,
                    ingredients: ingredients
                })
            });

            if (!logRes.ok) {
                const errData = await logRes.json().catch(() => ({}));
                throw new Error(errData.error || `Server error ${logRes.status}`);
            }
        }

        window.editingLogId = null;
        window.closeFoodModal();
        if (window.fetchNutritionData) window.fetchNutritionData();
    } catch (err) {
        console.error("Save custom food error:", err);
        alert(`Could not log food: ${err.message || 'Please check your inputs and try again.'}`);
    }
};

window.openLibraryModal = function () {
    const modal = document.getElementById('libraryModal');
    if (modal) {
        modal.classList.add('active');
        document.body.style.overflow = 'hidden';
        window.renderLibrary();
    }
}

window.closeLibraryModal = function () {
    const modal = document.getElementById('libraryModal');
    if (modal) modal.classList.remove('active');
    document.body.style.overflow = '';
}

window.renderLibrary = async function () {
    const list = document.getElementById('library-list');
    try {
        const res = await fetch('/api/nutrition/custom_foods');
        const library = await res.json();

        if (Object.keys(library).length === 0) {
            list.innerHTML = '<div style="grid-column: 1/-1; text-align: center; color: var(--text-secondary);">Library is empty.</div>';
            return;
        }

        list.innerHTML = Object.entries(library).map(([name, data]) => `
            <div class="card" style="margin-bottom: 0; background: rgba(255,255,255,0.02);">
                <div style="display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 0.5rem;">
                    <span style="font-size: 0.7rem; color: #10b981; font-weight: 700; text-transform: uppercase;">${data.category || 'Meal'}</span>
                    <button onclick="window.deleteLibraryItem('${name}')" title="Delete item" aria-label="Delete item" style="background:none; border:none; color:#f87171; cursor:pointer; opacity: 0.65; padding: 0.25rem; display: inline-flex; align-items: center; justify-content: center;" onmouseover="this.style.opacity=1" onmouseout="this.style.opacity=0.65"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg></button>
                </div>
                <div style="font-weight: 600; margin-bottom: 0.25rem;">${name}</div>
                <div style="font-size: 1.2rem; font-weight: 700; margin-bottom: 1rem;">${data.calories} kcal</div>
                <div style="font-size: 0.8rem; color: var(--text-secondary); line-height: 1.4;">
                    ${(data.ingredients || []).map(i => `${i.qty} ${i.unit} ${i.name}`).join(', ')}
                </div>
                <div style="display: flex; gap: 0.5rem; margin-top: 1.5rem;">
                    <button onclick="window.editLibraryItem('${name}')" class="range-btn" style="flex: 1; padding: 0.6rem; font-size: 0.8rem; background: rgba(56, 189, 248, 0.1); border: 1px solid rgba(56, 189, 248, 0.2); color: #38bdf8;">Edit</button>
                    <button onclick="window.logFromLibrary('${name}')" class="range-btn active" style="flex: 2; padding: 0.6rem; font-size: 0.8rem; background: #10b981;">Log This</button>
                </div>
            </div>
        `).join('');
    } catch (err) { console.error(err); }
}

window.deleteLibraryItem = async function (name) {
    if (!confirm(`Delete "${name}" from your library?`)) return;
    await fetch('/api/nutrition/delete_library_item', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name })
    });
    window.renderLibrary();
}

window.editLibraryItem = async function (name) {
    try {
        const res = await fetch('/api/nutrition/custom_foods');
        const library = await res.json();
        const data = library[name];
        if (!data) return;

        window.closeLibraryModal();
        window.openFoodModal('manual');
        window.showCustomFoodForm();

        document.getElementById('custom-name').value = name;
        document.getElementById('custom-category').value = data.category || 'Meal';

        const list = document.getElementById('ingredient-list');
        list.innerHTML = '';
        ingredientIndex = 0;

        let ingredients = [];
        if (Array.isArray(data.ingredients) && data.ingredients.length > 0) {
            ingredients = data.ingredients;
        } else if (typeof data.ingredients === 'string' && data.ingredients.trim()) {
            ingredients = data.ingredients.split('\n').filter(s => s.trim()).map(s => ({
                name: s.replace(/^-\s*/, '').trim(),
                qty: 1,
                unit: 'serving',
                calories: 0
            }));
        } else {
            ingredients = [{
                name: name,
                qty: 1,
                unit: 'serving',
                calories: data.calories || 0,
                protein_g: data.protein_g || 0,
                carbs_g: data.carbs_g || 0,
                fat_g: data.fat_g || 0,
                sugar_g: data.sugar_g || 0,
                caffeine_mg: data.caffeine_mg || 0,
                cholesterol_mg: data.cholesterol_mg || 0
            }];
        }

        ingredients.forEach(ing => {
            window.addIngredientRow(ing);
        });

        window.updateNutrientSummary();
    } catch (err) { console.error("Edit library item error:", err); }
}

window.logFromLibrary = async function (name) {
    let timeStr;
    const timeInput = document.getElementById('food-log-time');
    if (timeInput && timeInput.value) {
        timeStr = window.parseTimeString(timeInput.value) || timeInput.value;
    } else {
        timeStr = window.getEasternTime24H ? window.getEasternTime24H() : (new Date().getHours().toString().padStart(2, '0') + ':' + new Date().getMinutes().toString().padStart(2, '0'));
    }

    await fetch('/api/nutrition/log', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name, date: window.getLocalDateStr(window.activeNutritionDate), time: timeStr })
    });
    window.closeLibraryModal();
    window.closeFoodModal();
    if (window.fetchNutritionData) window.fetchNutritionData();
}

window.importLogs = async function (input) {
    if (!input.files || !input.files[0]) return;
    const formData = new FormData();
    formData.append('file', input.files[0]);
    try {
        const res = await fetch('/api/nutrition/import', { method: 'POST', body: formData });
        if (res.ok) {
            const data = await res.json();
            alert(`Imported ${data.count} logs.`);
            if (window.fetchNutritionData) window.fetchNutritionData();
        }
    } catch (e) { console.error(e); }
    finally { input.value = ''; }
}

// --- Frictionless Logging Logic ---

window.toggleFloatingQuickLog = function() {};

window.fetchProactiveSuggestions = async function() {
    try {
        const res = await fetch('/api/nutrition/proactive_suggestions');
        const data = await res.json();
        
        // 0. Update Streak Counter
        const streakBadge = document.getElementById('nutrition-streak-badge');
        const streakCount = document.getElementById('streak-count');
        const floatingBtn = document.querySelector('.floating-action-btn');

        if (streakBadge && streakCount && data.streak !== undefined) {
            streakCount.textContent = data.streak;
            streakBadge.style.display = 'flex'; // Always show once we have data
            
            // Check for danger state
            const progress = data.today_progress;
            const hour = window.getEasternHour ? window.getEasternHour() : new Date().getHours();
            let inDanger = false;
            if (data.streak > 0) {
                if (hour >= 11 && !progress.breakfast) inDanger = true;
                if (hour >= 16 && !progress.lunch) inDanger = true;
                if (hour >= 20 && !progress.dinner) inDanger = true;
            }
            
            if (inDanger) {
                streakBadge.classList.add('streak-danger');
            } else {
                streakBadge.classList.remove('streak-danger');
            }

            // Update Floating Action Button with Streak Badge
            if (floatingBtn) {
                let floatBadge = document.getElementById('floating-streak-badge');
                if (data.streak > 0) {
                    if (!floatBadge) {
                        floatBadge = document.createElement('div');
                        floatBadge.id = 'floating-streak-badge';
                        floatingBtn.appendChild(floatBadge);
                    }
                    floatBadge.textContent = data.streak;
                } else if (floatBadge) {
                    floatBadge.remove();
                }
            }
        }

        // 1. Update Quick Log Bar (Nutrition Grid)
        const bar = document.getElementById('quick-log-bar');
        if (bar && data.frequent) {
            bar.innerHTML = data.frequent.map(name => `
                <button class="quick-log-btn" onclick="window.quickLogOneShot('${name}')">
                    <span>➕</span> ${name}
                </button>
            `).join('');
            bar.style.display = 'flex';
        }

        // 2. Update Floating Bar Menu
        const floatBar = document.getElementById('floating-frequent-items');
        if (floatBar && data.frequent) {
            let itemsHtml = `
                <div style="font-size: 0.65rem; font-weight: 800; opacity: 0.5; margin-top: 0.5rem; margin-bottom: 0.3rem;">RECENTS</div>
                ${data.frequent.slice(0, 4).map(name => `
                    <button class="quick-log-btn" onclick="window.quickLogOneShot('${name}')" style="width: 100%; justify-content: flex-start; padding: 0.5rem;">
                        <span>➕</span> ${name}
                    </button>
                `).join('')}
                
                <div style="font-size: 0.65rem; font-weight: 800; opacity: 0.5; margin-top: 1rem; margin-bottom: 0.3rem;">STANDARD SIZES</div>
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 0.4rem;">
                    <button class="quick-log-btn" onclick="window.quickLogOneShot('Small Dinner')" style="font-size: 0.75rem; padding: 0.5rem;">Small (400)</button>
                    <button class="quick-log-btn" onclick="window.quickLogOneShot('Med Dinner')" style="font-size: 0.75rem; padding: 0.5rem;">Med (700)</button>
                    <button class="quick-log-btn" onclick="window.quickLogOneShot('Large Dinner')" style="font-size: 0.75rem; padding: 0.5rem;">Large (1000)</button>
                    <button class="quick-log-btn" onclick="window.openFoodModal('manual')" style="font-size: 0.75rem; padding: 0.5rem; background: rgba(255,255,255,0.05);">📝 Manual</button>
                </div>
            `;
            floatBar.innerHTML = itemsHtml;
        }

        // 3. Handle Yesterday's Meals (Copy Button)
        if (data.yesterday && data.yesterday.length > 0) {
            const lunch = data.yesterday.find(l => (l.name || '').toLowerCase().includes('lunch'));
            if (lunch && bar) {
                const existingCopy = document.getElementById('copy-yesterday-btn');
                if (existingCopy) existingCopy.remove();
                
                const copyBtn = document.createElement('button');
                copyBtn.id = 'copy-yesterday-btn';
                copyBtn.className = 'quick-log-btn';
                copyBtn.style.cssText = 'background: rgba(16, 185, 129, 0.2); border-color: #10b981;';
                copyBtn.onclick = () => window.copyYesterdayMeal(lunch.id);
                copyBtn.innerHTML = `<span>🔁</span> Copy Yesterday's Lunch`;
                bar.insertAdjacentElement('afterbegin', copyBtn);
            }
        }

        } catch (err) { console.error("Proactive fetch error:", err); }
}

window.showCoachToast = function() {};

window.quickLogOneShot = async function(name) {
    if (!name) return;
    
    // Immediate UI feedback
    const toastContainer = document.getElementById('coach-toast-container');
    const tempToast = document.createElement('div');
    tempToast.className = 'coach-toast';
    tempToast.style.background = 'rgba(16, 185, 129, 0.9)';
    tempToast.innerHTML = `<div class="loading-dots" style="font-size: 0.85rem; font-weight: 600;">Logging ${name}</div>`;
    if (toastContainer) toastContainer.appendChild(tempToast);

    try {
        const timeStr = window.getEasternTime24H ? window.getEasternTime24H() : (new Date().getHours().toString().padStart(2, '0') + ':' + new Date().getMinutes().toString().padStart(2, '0'));
        
        // Capture streak BEFORE log to check if completing day
        const oldStreakRes = await fetch('/api/nutrition/streak');
        const oldStreakData = await oldStreakRes.json();

        const res = await fetch('/api/nutrition/log', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ 
                name: name,
                date: window.getLocalDateStr(new Date()),
                time: timeStr
            })
        });

        if (res.ok) {
            const data = await res.json();
            const logged = data[0];
            
            // Check if day just completed
            const newStreakRes = await fetch('/api/nutrition/streak');
            const newStreakData = await newStreakRes.json();
            
            let message = `✅ Logged ${logged.name} (${logged.calories} kcal)`;
            let bg = 'rgba(16, 185, 129, 0.9)';
            
            // Celebration Logic
            if (!newStreakData.streak_in_danger && oldStreakData.streak_in_danger) {
                message = `🏆 Wow ${newStreakData.streak} days in a row remembering to log food!`;
                bg = 'linear-gradient(135deg, #f59e0b 0%, #d97706 100%)';
                // Trigger confetti if available or just shiny effect
                tempToast.classList.add('streak-celebration');
            }

            tempToast.style.background = bg;
            tempToast.innerHTML = `
                <div style="color: white; font-weight: 600; font-size: 0.85rem;">
                    ${message}
                </div>
                <button onclick="window.deleteFoodLog(${logged.id}); this.closest('.coach-toast').remove();" 
                    style="background: rgba(255,255,255,0.2); border: none; color: white; padding: 0.3rem 0.6rem; border-radius: 0.4rem; font-size: 0.7rem; cursor: pointer; margin-left: 1rem;">
                    Undo
                </button>
            `;
            setTimeout(() => { if(tempToast.parentNode) tempToast.remove(); }, 5000);
            
            // Refresh data
            if (window.fetchNutritionData) window.fetchNutritionData();
            window.fetchProactiveSuggestions();
        } else {
            tempToast.remove();
        }
    } catch (err) {
        console.error(err);
        tempToast.remove();
    }
}

window.copyYesterdayMeal = async function(logId) {
    try {
        const res = await fetch('/api/nutrition/copy_yesterday_meal', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: logId })
        });
        if (res.ok) {
            const data = await res.json();
            // Show toast
            const toastContainer = document.getElementById('coach-toast-container');
            const toast = document.createElement('div');
            toast.className = 'coach-toast';
            toast.style.background = 'rgba(16, 185, 129, 0.9)';
            toast.innerHTML = `<div style="font-weight: 600; font-size: 0.85rem;">✅ Copied: ${data.entry.name}</div>`;
            if (toastContainer) toastContainer.appendChild(toast);
            setTimeout(() => toast.remove(), 3000);

            if (window.fetchNutritionData) window.fetchNutritionData();
            window.fetchProactiveSuggestions();
        }
    } catch (err) { console.error(err); }
}

// Delegated focus selection for numerical inputs in the food table
document.addEventListener('DOMContentLoaded', () => {
    const ingList = document.getElementById('ingredient-list');
    if (ingList) {
        ingList.addEventListener('focusin', (e) => {
            if (e.target && e.target.matches('input[type="number"]')) {
                e.target.select();
            }
        });
    }
});

// Auto-sync food logs periodically and on visibility/focus
(function setupFoodLogAutoSync() {
    let lastKnownLogsHash = null;

    async function checkAndSyncFoodLogs() {
        const modal = document.getElementById('foodModal');
        if (modal && modal.classList.contains('active')) {
            return;
        }

        try {
            const dateStr = window.getLocalDateStr ? window.getLocalDateStr(window.activeNutritionDate || new Date()) : new Date().toLocaleDateString('en-CA');
            const res = await fetch(`/api/nutrition/logs?date=${dateStr}`);
            if (res.ok) {
                const logs = await res.json();
                const newHash = JSON.stringify(logs.map(l => [l.id, l.name, l.calories]));
                if (lastKnownLogsHash !== null && lastKnownLogsHash !== newHash) {
                    if (window.fetchNutritionData) {
                        window.fetchNutritionData();
                    }
                    if (window.fetchProactiveSuggestions) {
                        window.fetchProactiveSuggestions();
                    }
                    if (window.refreshCompanion) {
                        window.refreshCompanion();
                    }
                }
                lastKnownLogsHash = newHash;
            }
        } catch (e) {
            // Silently ignore poll errors
        }
    }

    // Check every 15 seconds
    setInterval(checkAndSyncFoodLogs, 15000);

    // Sync on tab visibility change or window focus
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
            checkAndSyncFoodLogs();
        }
    });
    window.addEventListener('focus', () => {
        checkAndSyncFoodLogs();
    });
})();


// JSON Food Import Handler (Automated & Hands-Off Logging)
window.submitJsonFoodLog = async function () {
    const input = document.getElementById('json-food-input');
    const submitBtn = document.getElementById('json-food-submit');
    const statusEl = document.getElementById('json-food-status');
    if (!input) return;

    const rawText = input.value.trim();
    if (!rawText) {
        if (statusEl) {
            statusEl.textContent = 'Please paste a JSON payload.';
            statusEl.style.color = '#f87171';
        }
        return;
    }

    let payload;
    try {
        payload = JSON.parse(rawText);
    } catch (err) {
        if (statusEl) {
            statusEl.textContent = `Invalid JSON: ${err.message}`;
            statusEl.style.color = '#f87171';
        }
        return;
    }

    // Client-side idempotency key per distinct payload so retries never create duplicates
    if (!payload.idempotency_key) {
        if (window._lastFoodPayloadText === rawText && window._lastFoodIdempotencyKey) {
            payload.idempotency_key = window._lastFoodIdempotencyKey;
        } else {
            const newKey = (window.crypto && typeof window.crypto.randomUUID === 'function')
                ? window.crypto.randomUUID()
                : `food_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
            window._lastFoodPayloadText = rawText;
            window._lastFoodIdempotencyKey = newKey;
            payload.idempotency_key = newKey;
        }
    }

    if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = 'Logging...';
    }
    if (statusEl) {
        statusEl.textContent = 'Sending...';
        statusEl.style.color = 'var(--text-secondary)';
    }

    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timeoutId = controller ? setTimeout(() => controller.abort(), 25000) : null;

    try {
        const urlParams = new URLSearchParams(window.location.search);
        const queryKey = urlParams.get('key') || urlParams.get('api_key') || localStorage.getItem('dashboard_api_key');
        const headers = {
            'Content-Type': 'application/json',
            'X-Idempotency-Key': payload.idempotency_key
        };
        if (queryKey) {
            headers['X-API-Key'] = queryKey;
        }

        const endpoint = queryKey ? `/api/food/log?key=${encodeURIComponent(queryKey)}` : '/api/food/log';
        const res = await fetch(endpoint, {
            method: 'POST',
            headers: headers,
            body: JSON.stringify(payload),
            signal: controller ? controller.signal : undefined
        });

        const data = await res.json();
        if (res.ok && data.success) {
            input.value = '';
            window._lastFoodPayloadText = null;
            window._lastFoodIdempotencyKey = null;
            if (statusEl) {
                const mealName = data.entry?.name || 'Meal';
                const kcal = data.entry?.totalKcal ? ` (${data.entry.totalKcal} kcal)` : '';
                statusEl.textContent = data.deduplicated
                    ? `✓ Already logged ${mealName}${kcal} (duplicate ignored).`
                    : `✓ Logged ${mealName}${kcal}!`;
                statusEl.style.color = '#10b981';
                setTimeout(() => {
                    if (statusEl && statusEl.textContent.startsWith('✓')) {
                        statusEl.textContent = '';
                    }
                }, 6000);
            }
            if (window.fetchNutritionData) {
                window.fetchNutritionData();
            }
            if (window.fetchProactiveSuggestions) {
                window.fetchProactiveSuggestions();
            }
        } else {
            const errorMsg = data.message || data.error || `Server returned ${res.status}`;
            if (statusEl) {
                statusEl.textContent = `Error: ${errorMsg}`;
                statusEl.style.color = '#f87171';
            }
        }
    } catch (err) {
        console.error('JSON food log error:', err);
        if (statusEl) {
            const isTimeout = err && err.name === 'AbortError';
            statusEl.textContent = isTimeout
                ? 'Request timed out — check your food list before retrying (entry may have saved).'
                : 'Network error — check your food list before retrying (entry may have saved).';
            statusEl.style.color = '#fbbf24';
        }
        // Check server state so user can see if the entry landed
        if (window.fetchNutritionData) {
            window.fetchNutritionData();
        }
    } finally {
        if (timeoutId) clearTimeout(timeoutId);
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.textContent = 'Log Meal (JSON)';
        }
    }
};

// Enable Ctrl+Enter / Cmd+Enter inside json-food-input
document.addEventListener('DOMContentLoaded', () => {
    const jsonInput = document.getElementById('json-food-input');
    if (jsonInput) {
        jsonInput.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                window.submitJsonFoodLog();
            }
        });
    }
});
