const form = document.getElementById("create-form");
const message = document.getElementById("form-message");
const submit = form.querySelector('button[type="submit"]');

function showError(text) {
    message.textContent = text;
    message.hidden = false;
    message.scrollIntoView({ block: "nearest" });
}

form.addEventListener("submit", async (event) => {
    event.preventDefault();
    message.hidden = true;
    submit.disabled = true;

    const data = new FormData(form);
    const type = data.get("drive_type");
    const body = {
        label: data.get("label").trim(),
        machine_id: data.get("machine_id"),
        folder_path: data.get("folder_path").trim(),
        for_parity: type === "parity",
        for_replication: type === "replication",
        max_usage: Number(data.get("max_usage")),
    };

    try {
        const response = await fetch("/drives/create", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });

        if (!response.ok) {
            const error = await response.json().catch(() => null);
            const detail = error?.detail;
            const text = Array.isArray(detail)
                ? detail.map((item) => `${item.loc.at(-1)}: ${item.msg}`).join(", ")
                : detail;
            showError(text || `Could not create the drive (HTTP ${response.status}).`);
            submit.disabled = false;
            return;
        }

        window.location.href = "/storage";
    } catch {
        showError("Could not reach the server. Check that the node is running, then try again.");
        submit.disabled = false;
    }
});