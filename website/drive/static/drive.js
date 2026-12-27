document.querySelectorAll(".drive").forEach(drive => {
    drive.addEventListener("click", () => {
        window.location.href = drive.dataset.link;
    });
});


function formatBytes(bytes) {
    if (bytes === 0) return "0 B";

    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    const index = Math.floor(Math.log(bytes) / Math.log(1024));

    return `${(bytes / Math.pow(1024, index)).toFixed(2)} ${units[index]}`;
}

const used = Number(document.getElementById("used-storage").dataset.bytes);
const available = Number(document.getElementById("available-storage").dataset.bytes);

const total = used + available;
const percentage = total > 0 ? (used / total) * 100 : 0;

document.getElementById("used-storage").textContent = formatBytes(used);
document.getElementById("available-storage").textContent = formatBytes(available);
document.getElementById("total-storage").textContent = formatBytes(total);

document.getElementById("capacity-percentage").textContent = `${percentage.toFixed(1)}%`;

const capacityFill = document.getElementById("capacity-fill");

capacityFill.style.width = `${percentage}%`;

if (percentage >= 90) {
    capacityFill.style.backgroundColor = "rgb(230, 75, 75)";
} else if (percentage >= 75) {
    capacityFill.style.backgroundColor = "rgb(255, 183, 50)";
}
