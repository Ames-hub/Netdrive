document.querySelectorAll(".drive").forEach(drive => {
    drive.addEventListener("click", () => {
        window.location.href = drive.dataset.link;
    });
});

document.getElementById("eject-drive").addEventListener("click", async () => {
    if (!confirm("Are you sure you want to eject this drive? All data will be evacuated first.")) {
        return;
    }

    const button = document.getElementById("eject-drive");
    button.disabled = true;
    button.textContent = "Ejecting...";

    try {
        const response = await fetch(
            `/drive/eject/${encodeURIComponent(drive_id)}`,
            { method: "DELETE" }
        );

        if (!response.ok) {
            throw new Error(await response.text());
        }

        alert("Drive successfully ejected!");
        window.location.href = "/storage";
    } catch (error) {
        alert(`Failed to eject drive: ${error.message}`);
        button.disabled = false;
        button.textContent = "⛓ Eject Drive";
    }
});