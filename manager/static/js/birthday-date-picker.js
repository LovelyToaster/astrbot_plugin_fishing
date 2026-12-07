(() => {
    const picker = document.getElementById("birthday-date-picker");
    const fallback = document.getElementById("birthday-date-fallback");
    const month = document.getElementById("month");
    const day = document.getElementById("day");
    const details = picker.querySelector("details");
    const summary = details.querySelector("summary");
    const value = document.getElementById("birthday-date-value");
    const calendarMonth = document.getElementById("birthday-calendar-month");
    const days = document.getElementById("birthday-calendar-days");
    const error = document.getElementById("birthday-date-error");
    const daysPerMonth = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

    function updateDateLabel() {
        value.textContent = month.value && day.value
            ? `${month.value} 月 ${day.value} 日`
            : "选择月日";
    }

    function renderDays() {
        const total = daysPerMonth[Number(calendarMonth.value) - 1];
        const buttons = [];
        for (let date = 1; date <= total; date += 1) {
            const button = document.createElement("button");
            const selected = calendarMonth.value === month.value && date === Number(day.value);
            button.type = "button";
            button.className = selected ? "btn btn-sm btn-primary px-0" : "btn btn-sm btn-outline-secondary px-0";
            button.textContent = String(date);
            button.setAttribute("aria-label", `${calendarMonth.value} 月 ${date} 日`);
            button.setAttribute("aria-pressed", String(selected));
            button.addEventListener("click", () => {
                month.value = calendarMonth.value;
                day.value = String(date);
                updateDateLabel();
                error.hidden = true;
                summary.removeAttribute("aria-invalid");
                details.open = false;
                summary.focus();
            });
            buttons.push(button);
        }
        days.replaceChildren(...buttons);
    }

    details.addEventListener("toggle", () => {
        if (details.open) {
            calendarMonth.value = month.value || String(new Date().getMonth() + 1);
            renderDays();
        }
    });
    calendarMonth.addEventListener("change", renderDays);
    picker.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && details.open) {
            details.open = false;
            summary.focus();
        }
    });
    document.addEventListener("click", (event) => {
        if (!picker.contains(event.target)) {
            details.open = false;
        }
    });
    fallback.addEventListener("invalid", (event) => {
        event.preventDefault();
        details.open = true;
        error.hidden = false;
        summary.setAttribute("aria-invalid", "true");
        summary.focus();
    }, true);

    updateDateLabel();
    fallback.hidden = true;
    fallback.classList.add("d-none");
    picker.hidden = false;
})();
