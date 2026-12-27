document.querySelectorAll(".drive").forEach(drive => {
    drive.addEventListener("click", () => {
        window.location.href = drive.dataset.link;
    });
});

const storageData = JSON.parse(
    document.getElementById("storage-data").textContent
);

const categories = [
    {
        name: "File storage",
        value: storageData.used,
        color: "#4b9bdb",
        element: "storage-files"
    },
    {
        name: "Parity",
        value: storageData.parity,
        color: "#e5a442",
        element: "storage-parity"
    },
    {
        name: "Replication",
        value: storageData.replication,
        color: "#a477d4",
        element: "storage-replication"
    },
    {
        name: "Free space",
        value: storageData.free,
        color: "#555",
        element: "storage-free"
    }
];

function formatStorage(bytes) {
    return `${(bytes / (1024 ** 3)).toFixed(2)} GB`;
}

// Update storage legend
categories.forEach(category => {
    document.getElementById(category.element).textContent =
        formatStorage(category.value);
});

// Calculate total used storage
const used = storageData.capacity - storageData.free;

const percentage = storageData.capacity > 0
    ? (used / storageData.capacity) * 100
    : 0;

// Create chart
const canvas = document.getElementById("storage-chart-canvas");

new Chart(canvas, {
    type: "doughnut",

    data: {
        labels: categories.map(category => category.name),

        datasets: [{
            data: categories.map(category => category.value),

            backgroundColor: categories.map(category => category.color),

            borderWidth: 0,
            hoverOffset: 6
        }]
    },

    options: {
        responsive: true,
        maintainAspectRatio: false,

        cutout: "75%",

        plugins: {
            legend: {
                display: false
            },

            tooltip: {
                callbacks: {
                    label: function(context) {
                        return `${context.label}: ${formatStorage(context.raw)}`;
                    }
                }
            }
        }
    },

    plugins: [{
        id: "centerText",

        afterDraw(chart) {
            const { ctx, chartArea } = chart;

            if (!chartArea) {
                return;
            }

            const centerX = (chartArea.left + chartArea.right) / 2;
            const centerY = (chartArea.top + chartArea.bottom) / 2;

            ctx.save();

            ctx.textAlign = "center";
            ctx.textBaseline = "middle";

            ctx.font = "bold 28px Inter";
            ctx.fillStyle = "#ffffff";

            ctx.fillText(
                `${percentage.toFixed(1)}%`,
                centerX,
                centerY - 8
            );

            ctx.font = "14px Inter";
            ctx.fillStyle = "#ffffff";

            ctx.fillText(
                "Used",
                centerX,
                centerY + 19
            );

            ctx.restore();
        }
    }]
});

const driveData = JSON.parse(
    document.getElementById("drive-data").textContent
);

const driveCategories = [
    {
        name: "Storage Drives",
        value: driveData.storage,
        color: "#4b9bdb",
        element: "drives-storage-count"
    },
    {
        name: "Parity Drives",
        value: driveData.parity,
        color: "#e5a442",
        element: "drives-parity-count"
    },
    {
        name: "Replication Drives",
        value: driveData.replication,
        color: "#a477d4",
        element: "drives-replication-count"
    }
];

// Update legend
driveCategories.forEach(category => {
    document.getElementById(category.element).textContent =
        category.value;
});

// Create chart
const drivesCanvas = document.getElementById("drives-chart-canvas");

new Chart(drivesCanvas, {
    type: "doughnut",

    data: {
        labels: driveCategories.map(category => category.name),

        datasets: [{
            data: driveCategories.map(category => category.value),

            backgroundColor: driveCategories.map(category => category.color),

            borderWidth: 0,
            hoverOffset: 6
        }]
    },

    options: {
        responsive: true,
        maintainAspectRatio: false,

        cutout: "75%",

        plugins: {
            legend: {
                display: false
            },

            tooltip: {
                callbacks: {
                    label: function(context) {
                        return `${context.label}: ${context.raw} drives`;
                    }
                }
            }
        }
    },

    plugins: [{
        id: "driveCenterText",

        afterDraw(chart) {
            const { ctx, chartArea } = chart;

            if (!chartArea) {
                return;
            }

            const centerX = (chartArea.left + chartArea.right) / 2;
            const centerY = (chartArea.top + chartArea.bottom) / 2;

            ctx.save();

            ctx.textAlign = "center";
            ctx.textBaseline = "middle";

            ctx.font = "bold 28px Inter";
            ctx.fillStyle = "#ffffff";

            ctx.fillText(
                driveData.total,
                centerX,
                centerY - 8
            );

            ctx.font = "14px Inter";
            ctx.fillStyle = "#aaaaaa";

            ctx.fillText(
                "Drives",
                centerX,
                centerY + 19
            );

            ctx.restore();
        }
    }]
});

const machineData = JSON.parse(
    document.getElementById("machine-data").textContent
);

const machineCategories = [
    {
        name: "Online Machines",
        value: machineData.online,
        color: "#4caf78",
        element: "machine-online-count"
    },
    {
        name: "Offline Machines",
        value: machineData.offline,
        color: "#d65b5b",
        element: "machine-offline-count"
    }
];

// Update legend counts
machineCategories.forEach(category => {
    document.getElementById(category.element).textContent = category.value;
});

const machineCanvas = document.getElementById("machine-chart-canvas");

new Chart(machineCanvas, {
    type: "doughnut",
    data: {
        labels: machineCategories.map(category => category.name),
        datasets: [{
            data: machineCategories.map(category => category.value),
            backgroundColor: machineCategories.map(category => category.color),
            borderWidth: 0,
            hoverOffset: 6
        }]
    },
    options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "75%",
        plugins: {
            legend: {
                display: false
            },
            tooltip: {
                callbacks: {
                    label: function(context) {
                        return `${context.label}: ${context.raw} machines`;
                    }
                }
            }
        }
    },
    plugins: [{
        id: "machineCenterText",
        afterDraw(chart) {
            const { ctx, chartArea } = chart;

            if (!chartArea) return;

            const centerX = (chartArea.left + chartArea.right) / 2;
            const centerY = (chartArea.top + chartArea.bottom) / 2;

            const offlinePercentage = machineData.total > 0
                ? Math.round((machineData.offline / machineData.total) * 100)
                : null;

            ctx.save();
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";

            ctx.font = "bold 28px Inter";
            ctx.fillStyle = "#ffffff";
            ctx.fillText(
                offlinePercentage === null ? "N/A" : `${offlinePercentage}%`,
                centerX,
                centerY - 8
            );

            ctx.font = "14px Inter";
            ctx.fillStyle = "#aaaaaa";
            ctx.fillText("Offline", centerX, centerY + 19);

            ctx.restore();
        }
    }]
});