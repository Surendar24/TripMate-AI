let currentThreadId = localStorage.getItem("travel_thread_id") || null;
let latestAnswerMarkdown = "";
let waitingForApproval = false;

const AGENT_LABELS = {
  flight_agent: "✈️ Flight Agent",
  hotel_agent: "🏨 Hotel Agent",
  weather_agent: "🌦️ Weather Agent",
  budget_agent: "💰 Budget Agent",
  itinerary_agent: "🗓️ Itinerary Agent"
};

function setPrompt(text) {
  document.getElementById("userInput").value = text;
}

function setLoading(isLoading, mode = "draft") {
  const sendBtn = document.getElementById("sendBtn");
  const btnText = document.getElementById("btnText");
  const btnLoader = document.getElementById("btnLoader");
  const approveBtn = document.getElementById("approveBtn");
  const reviseBtn = document.getElementById("reviseBtn");

  sendBtn.disabled = isLoading;
  approveBtn.disabled = isLoading;
  reviseBtn.disabled = isLoading;

  if (isLoading && mode === "draft") {
    btnText.classList.add("hidden");
    btnLoader.classList.remove("hidden");
  } else {
    btnText.classList.remove("hidden");
    btnLoader.classList.add("hidden");
  }
}

function showError(message) {
  const errorBox = document.getElementById("errorBox");
  errorBox.textContent = message;
  errorBox.classList.remove("hidden");
  errorBox.scrollIntoView({ behavior: "smooth", block: "center" });
}

function hideError() {
  const errorBox = document.getElementById("errorBox");
  errorBox.classList.add("hidden");
  errorBox.textContent = "";
}

function renderMarkdown(element, markdown) {
  if (typeof marked !== "undefined") {
    element.innerHTML = marked.parse(markdown || "");
  } else {
    element.innerText = markdown || "";
  }
}

function showWorkflow(data) {
  const section = document.getElementById("workflowSection");
  const reasoning = document.getElementById("supervisorReasoning");
  const chips = document.getElementById("agentChips");
  const guardrailBadge = document.getElementById("guardrailBadge");

  reasoning.textContent = data.supervisor_reasoning || "Supervisor routing completed.";
  chips.innerHTML = "";

  (data.selected_agents || []).forEach((agent) => {
    const chip = document.createElement("span");
    chip.className = "agent-chip";
    chip.textContent = AGENT_LABELS[agent] || agent;
    chips.appendChild(chip);
  });

  if (data.guardrail_allowed === false) {
    guardrailBadge.textContent = "Guardrail blocked";
    guardrailBadge.classList.add("blocked");
  } else {
    guardrailBadge.textContent = "Guardrail passed";
    guardrailBadge.classList.remove("blocked");
  }

  section.classList.remove("hidden");
}

function showResult(answer, threadId, isDraft = false) {
  latestAnswerMarkdown = answer || "";

  const resultSection = document.getElementById("resultSection");
  const resultBox = document.getElementById("resultBox");
  const threadInfo = document.getElementById("threadInfo");
  const resultTitle = document.getElementById("resultTitle");

  renderMarkdown(resultBox, latestAnswerMarkdown);
  threadInfo.textContent = `Thread ID: ${threadId}`;
  resultTitle.textContent = isDraft ? "Draft Travel Plan" : "Your Final AI Travel Plan";
  resultSection.classList.remove("hidden");

  resultSection.scrollIntoView({
    behavior: "smooth",
    block: "start"
  });
}

function showApproval(data) {
  waitingForApproval = true;
  const section = document.getElementById("approvalSection");
  const approvalRequest = document.getElementById("approvalRequest");
  approvalRequest.textContent = data.approval_request ||
    "Approve the draft or provide feedback before the final plan is generated.";
  section.classList.remove("hidden");
}

function hideApproval() {
  waitingForApproval = false;
  document.getElementById("approvalSection").classList.add("hidden");
  document.getElementById("approvalFeedback").value = "";
}

async function sendMessage() {
  hideError();

  if (waitingForApproval) {
    showError("Please approve or revise the current draft before starting another plan.");
    return;
  }

  const input = document.getElementById("userInput");
  const message = input.value.trim();

  if (!message) {
    showError("Please enter your travel request first.");
    return;
  }

  setLoading(true, "draft");

  try {
    const response = await fetch("/api/travel", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        message: message,
        thread_id: currentThreadId
      })
    });

    const data = await response.json();

    if (!response.ok || !data.success) {
      throw new Error(data.error || "Something went wrong.");
    }

    currentThreadId = data.thread_id;
    localStorage.setItem("travel_thread_id", currentThreadId);

    showWorkflow(data);

    if (data.requires_approval) {
      showResult(data.itinerary || data.answer, data.thread_id, true);
      showApproval(data);
    } else {
      hideApproval();
      showResult(data.answer, data.thread_id, false);
    }
  } catch (error) {
    showError(error.message);
  } finally {
    setLoading(false, "draft");
  }
}

async function submitApproval(approved) {
  hideError();

  if (!currentThreadId || !waitingForApproval) {
    showError("There is no draft waiting for approval.");
    return;
  }

  const feedbackInput = document.getElementById("approvalFeedback");
  const feedback = feedbackInput.value.trim();

  if (!approved && !feedback) {
    showError("Please enter revision feedback before requesting changes.");
    feedbackInput.focus();
    return;
  }

  setLoading(true, "approval");

  try {
    const response = await fetch("/api/travel/approve", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        thread_id: currentThreadId,
        approved: approved,
        feedback: feedback
      })
    });

    const data = await response.json();

    if (!response.ok || !data.success) {
      throw new Error(data.error || "Could not resume the travel workflow.");
    }

    showWorkflow(data);
    hideApproval();
    showResult(data.answer, data.thread_id, false);
  } catch (error) {
    showError(error.message);
  } finally {
    setLoading(false, "approval");
  }
}

function copyResult() {
  const resultBox = document.getElementById("resultBox");
  const text = resultBox.innerText;

  if (!text) {
    return;
  }

  navigator.clipboard.writeText(text)
    .then(() => {
      const copyBtn = document.querySelector(".copy-btn");
      const oldText = copyBtn.textContent;
      copyBtn.textContent = "Copied!";

      setTimeout(() => {
        copyBtn.textContent = oldText;
      }, 1400);
    })
    .catch(() => {
      showError("Could not copy result.");
    });
}

// Builds a PDF from the plan's rendered text. The text is written directly to the
// PDF (not a picture of the page), so it stays selectable and page breaks are
// handled by this code instead of being cut by an image slicer.
function buildPlanPdf(root, title) {
  const { jsPDF } = window.jspdf;
  const doc = new jsPDF({ unit: "mm", format: "a4", orientation: "portrait" });

  const PAGE_WIDTH = 210;
  const PAGE_HEIGHT = 297;
  const MARGIN = 15;
  const MAX_WIDTH = PAGE_WIDTH - MARGIN * 2;
  let y = MARGIN;

  const startNewPageIfNeeded = (height) => {
    if (y + height > PAGE_HEIGHT - MARGIN) {
      doc.addPage();
      y = MARGIN;
    }
  };

  // The built-in PDF fonts only cover Latin characters, so drop emoji and other symbols.
  const cleanText = (text) =>
    text
      .replace(/\s+/g, " ")
      .replace(/[^\x20-\x7E\xA0-\xFF–—‘’“”•€]/g, "")
      .trim();

  const writeText = (text, options = {}) => {
    const { size = 10, bold = false, color = [31, 41, 55], indent = 0, after = 1.5, mono = false } = options;
    const content = cleanText(text);
    if (!content) return;

    doc.setFont(mono ? "courier" : "helvetica", bold ? "bold" : "normal");
    doc.setFontSize(size);
    doc.setTextColor(...color);

    const lineHeight = size * 0.45; // millimetres per line
    const lines = doc.splitTextToSize(content, MAX_WIDTH - indent);
    lines.forEach((line) => {
      startNewPageIfNeeded(lineHeight);
      doc.text(line, MARGIN + indent, y + lineHeight * 0.75);
      y += lineHeight;
    });
    y += after;
  };

  const writeTable = (table) => {
    Array.from(table.rows).forEach((row) => {
      const cells = Array.from(row.cells);
      const isHeader = cells.some((cell) => cell.tagName === "TH");
      const line = cells.map((cell) => cleanText(cell.textContent)).join("   |   ");
      writeText(line, { size: 9.5, bold: isHeader, after: 0.8 });
    });
    y += 2;
  };

  const writeList = (list, depth) => {
    const ordered = list.tagName === "OL";
    let number = 1;

    Array.from(list.children).forEach((item) => {
      if (item.tagName !== "LI") return;

      const marker = ordered ? `${number++}.` : "-";
      // This item's own text, leaving out any nested lists (they are written below it).
      const ownText = Array.from(item.childNodes)
        .filter((node) => !(node.nodeType === Node.ELEMENT_NODE && /^(UL|OL)$/.test(node.tagName)))
        .map((node) => node.textContent)
        .join(" ");

      writeText(`${marker} ${ownText}`, { indent: 4 + depth * 5, after: 1 });

      Array.from(item.children)
        .filter((child) => /^(UL|OL)$/.test(child.tagName))
        .forEach((sub) => writeList(sub, depth + 1));
    });
    y += 1;
  };

  const walk = (node) => {
    node.childNodes.forEach((child) => {
      if (child.nodeType === Node.TEXT_NODE) {
        writeText(child.textContent);
        return;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) return;

      const tag = child.tagName;
      if (tag === "H1") {
        writeText(child.textContent, { size: 18, bold: true, color: [15, 23, 42], after: 3 });
      } else if (tag === "H2") {
        writeText(child.textContent, { size: 14, bold: true, color: [37, 99, 235], after: 2 });
      } else if (/^H[3-6]$/.test(tag)) {
        writeText(child.textContent, { size: 12, bold: true, color: [15, 23, 42], after: 2 });
      } else if (tag === "P") {
        writeText(child.textContent, { after: 2 });
      } else if (tag === "UL" || tag === "OL") {
        writeList(child, 0);
      } else if (tag === "TABLE") {
        writeTable(child);
      } else if (tag === "PRE") {
        writeText(child.textContent, { mono: true, size: 9 });
      } else if (tag === "BLOCKQUOTE") {
        writeText(child.textContent, { indent: 4, color: [75, 85, 99] });
      } else if (tag === "HR") {
        startNewPageIfNeeded(4);
        doc.setDrawColor(226, 232, 240);
        doc.line(MARGIN, y, PAGE_WIDTH - MARGIN, y);
        y += 4;
      } else {
        walk(child);
      }
    });
  };

  writeText(title, { size: 20, bold: true, color: [15, 23, 42], after: 4 });
  walk(root);

  // Page numbers are added once the total is known.
  const pageCount = doc.getNumberOfPages();
  for (let page = 1; page <= pageCount; page++) {
    doc.setPage(page);
    doc.setFont("helvetica", "normal");
    doc.setFontSize(8);
    doc.setTextColor(107, 114, 128);
    doc.text(`Page ${page} of ${pageCount}`, PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 8, { align: "right" });
  }

  return doc;
}

// Saves the travel plan as ai-travel-plan.pdf. The browser downloads it directly,
// without a print dialog.
function downloadPDF() {
  const resultBox = document.getElementById("resultBox");

  if (!latestAnswerMarkdown || !resultBox) {
    showError("No travel plan available to download.");
    return;
  }

  if (!window.jspdf) {
    showError("The PDF library did not load. Check your internet connection and try again.");
    return;
  }

  const downloadBtn = document.querySelector(".download-btn");
  const oldText = downloadBtn.textContent;
  downloadBtn.textContent = "Preparing PDF...";
  downloadBtn.disabled = true;

  try {
    buildPlanPdf(resultBox, "AI Travel Plan").save("ai-travel-plan.pdf");
  } catch (error) {
    console.error("PDF generation failed:", error);
    showError("Could not download PDF.");
  } finally {
    downloadBtn.textContent = oldText;
    downloadBtn.disabled = false;
  }
}

document.addEventListener("keydown", function(event) {
  if (event.ctrlKey && event.key === "Enter") {
    sendMessage();
  }
});
