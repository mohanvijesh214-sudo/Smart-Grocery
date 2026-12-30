/* Smart Grocery Voice Assistant (Web Speech API) & Product Barcode Scanner */
(function () {
  function getCsrfToken() {
    const csrfInput = document.querySelector("[name=csrfmiddlewaretoken]");
    if (csrfInput && csrfInput.value) return csrfInput.value;
    const match = document.cookie.match(/csrftoken=([^;]+)/);
    return match ? match[1] : "";
  }

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken(),
        "X-Requested-With": "XMLHttpRequest",
      },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(function () {
      return { ok: false, error: "Unexpected server response." };
    });
    if (!res.ok) {
      throw new Error(data.error || "Request failed (" + res.status + ").");
    }
    return data;
  }

  // -------------------------------------------------------------------------
  // Voice Assistant
  // -------------------------------------------------------------------------
  let recognition = null;
  let isListening = false;
  let currentVoiceProduct = null;

  function setVoiceListeningState(active, statusText) {
    isListening = active;
    const btn = document.getElementById("sg-voice-listen-btn");
    const icon = document.getElementById("sg-voice-listen-icon");
    const label = document.getElementById("sg-voice-listen-label");
    const status = document.getElementById("sg-voice-status");
    const fab = document.getElementById("sg-mic-fab");

    if (btn) btn.classList.toggle("sg-mic-listening", active);
    if (fab) fab.classList.toggle("sg-mic-listening", active);
    if (icon) icon.textContent = active ? "graphic_eq" : "mic";
    if (label) label.textContent = active ? "Listening... tap to stop" : "Tap to speak";
    if (status && statusText) status.textContent = statusText;
  }

  function showVoiceFeedback(msg, isError) {
    const box = document.getElementById("sg-voice-feedback");
    const msgEl = document.getElementById("sg-voice-message");
    if (!box || !msgEl) return;
    box.classList.remove("hidden");
    msgEl.textContent = msg;
    msgEl.className = "font-semibold text-sm " + (isError ? "text-on-urgent-tint" : "text-on-surface");
  }

  async function processVoiceCommand(transcript) {
    const input = document.getElementById("sg-voice-input");
    if (input) input.value = transcript;
    const preview = document.getElementById("sg-voice-preview");
    if (preview) preview.classList.add("hidden");
    showVoiceFeedback("Thinking...", false);

    try {
      const data = await postJson("/api/smart/parse-voice/", { transcript: transcript });
      if (data.intent === "theme") {
        const root = document.documentElement;
        const wantDark = data.theme === "dark";
        if (root.classList.contains("dark") !== wantDark && window.toggleTheme) {
          window.toggleTheme();
        }
        showVoiceFeedback(data.message, false);
        setTimeout(function () { window.closeModal("sg-voice-modal"); }, 650);
      } else if (data.intent === "navigate") {
        showVoiceFeedback(data.message, false);
        setTimeout(function () { window.location.href = data.url; }, 450);
      } else if (data.intent === "open_modal") {
        showVoiceFeedback(data.message, false);
        window.closeModal("sg-voice-modal");
        if (data.modal === "sg-scanner-modal") {
          window.openScannerModal();
        } else {
          window.openModal(data.modal);
        }
      } else if (data.intent === "add_item" && data.product) {
        currentVoiceProduct = data.product;
        showVoiceFeedback(data.message, false);
        document.getElementById("sg-vp-name").value = data.product.name;
        document.getElementById("sg-vp-qty").value = data.product.quantity;
        document.getElementById("sg-vp-price").value = data.product.estimated_price || "0";
        document.getElementById("sg-vp-expiry").value = data.product.expiry_date || "";
        document.getElementById("sg-vp-reason").textContent = data.product.expiry_reason || "";
        if (preview) preview.classList.remove("hidden");
      } else {
        showVoiceFeedback(data.message || "Try saying: 'Add 2 kg rice' or 'Open inventory'.", false);
      }
    } catch (err) {
      showVoiceFeedback(err.message || "Could not process voice command.", true);
    }
  }

  async function saveVoiceProduct(target) {
    if (!currentVoiceProduct) return;
    const payload = {
      target: target,
      name: document.getElementById("sg-vp-name").value.trim(),
      quantity: document.getElementById("sg-vp-qty").value,
      price: document.getElementById("sg-vp-price").value || "0",
      expiry_date: document.getElementById("sg-vp-expiry").value,
      unit: currentVoiceProduct.unit || "piece",
      category: currentVoiceProduct.category || "other",
      storage_location: currentVoiceProduct.storage_location || "Pantry",
    };
    try {
      const res = await postJson("/api/smart/add/", payload);
      showVoiceFeedback(res.message, false);
      document.getElementById("sg-voice-preview").classList.add("hidden");
      currentVoiceProduct = null;
      setTimeout(function () {
        if (location.pathname === "/shopping-list/" || location.pathname === "/inventory/" || location.pathname === "/") {
          location.reload();
        }
      }, 900);
    } catch (err) {
      showVoiceFeedback(err.message, true);
    }
  }

  function startOrStopListening() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      setVoiceListeningState(false, "Voice mic is not supported in this browser. Type your command below.");
      const inp = document.getElementById("sg-voice-input");
      if (inp) inp.focus();
      return;
    }

    if (isListening && recognition) {
      try { recognition.stop(); } catch (_) {}
      setVoiceListeningState(false, "Stopped listening.");
      return;
    }

    recognition = new SpeechRec();
    recognition.lang = "en-IN";
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;

    let finalTranscript = "";
    recognition.onstart = function () {
      setVoiceListeningState(true, "Listening... speak now (e.g. 'Add 2 kg rice').");
    };
    recognition.onresult = function (event) {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const piece = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          finalTranscript += piece;
        } else {
          interim += piece;
        }
      }
      const inp = document.getElementById("sg-voice-input");
      if (inp) inp.value = (finalTranscript || interim).trim();
    };
    recognition.onerror = function (event) {
      const errMap = {
        "not-allowed": "Microphone permission denied. Allow mic access or type below.",
        "no-speech": "No speech heard. Tap the mic and try again.",
        "audio-capture": "No microphone found. Type your command below.",
      };
      setVoiceListeningState(false, errMap[event.error] || "Mic error (" + event.error + "). Type your command below.");
    };
    recognition.onend = function () {
      setVoiceListeningState(false, finalTranscript ? "Got it!" : "Tap the mic to speak again.");
      if (finalTranscript.trim()) {
        processVoiceCommand(finalTranscript.trim());
      }
    };
    try {
      recognition.start();
    } catch (_) {
      setVoiceListeningState(false, "Could not start mic. Type your command below.");
    }
  }

  window.openVoiceModal = function () {
    window.openModal("sg-voice-modal");
  };

  // -------------------------------------------------------------------------
  // Product Scanner (Camera Barcode + Photo Upload + Auto Expiry Date)
  // -------------------------------------------------------------------------
  let mediaStream = null;
  let scanInterval = null;
  let html5QrScanner = null;

  function setScannerStatus(text) {
    const el = document.getElementById("sg-scanner-status");
    if (el) el.textContent = text;
  }

  function showScanMsg(text, isError) {
    const el = document.getElementById("sg-scan-msg");
    if (!el) return;
    el.classList.remove("hidden");
    el.textContent = text;
    el.className = "mt-3 px-3.5 py-2.5 rounded-xl text-xs font-semibold " + (
      isError ? "bg-urgent-tint text-on-urgent-tint" : "bg-brand-green-tint text-on-brand-green-tint"
    );
  }

  function stopCamera() {
    if (scanInterval) {
      clearInterval(scanInterval);
      scanInterval = null;
    }
    if (mediaStream) {
      mediaStream.getTracks().forEach(function (t) { t.stop(); });
      mediaStream = null;
    }
    if (html5QrScanner) {
      try {
        html5QrScanner.stop().catch(function () {});
        html5QrScanner.clear();
      } catch (_) {}
      html5QrScanner = null;
    }
    const video = document.getElementById("sg-camera-video");
    const reader = document.getElementById("sg-camera-reader");
    const placeholder = document.getElementById("sg-camera-placeholder");
    const startBtn = document.getElementById("sg-start-cam-btn");
    const stopBtn = document.getElementById("sg-stop-cam-btn");
    if (video) { video.srcObject = null; video.classList.add("hidden"); }
    if (reader) reader.classList.add("hidden");
    if (placeholder) placeholder.classList.remove("hidden");
    if (startBtn) startBtn.classList.remove("hidden");
    if (stopBtn) stopBtn.classList.add("hidden");
  }

  async function lookupAndPopulate(query) {
    if (!query || !query.trim()) return;
    const qInput = document.getElementById("sg-scan-query");
    if (qInput) qInput.value = query.trim();
    const msgEl = document.getElementById("sg-scan-msg");
    if (msgEl) msgEl.classList.add("hidden");

    try {
      const data = await postJson("/api/smart/lookup-product/", { query: query.trim() });
      const p = data.product;
      const form = document.getElementById("sg-scan-result-form");
      if (form) form.classList.remove("hidden");

      document.getElementById("sg-sr-name").value = p.name || "";
      document.getElementById("sg-sr-qty").value = p.quantity || "1";
      document.getElementById("sg-sr-unit").value = p.unit || "piece";
      document.getElementById("sg-sr-price").value = p.estimated_price || "0";
      document.getElementById("sg-sr-category").value = p.category || "other";
      document.getElementById("sg-sr-location").value = p.storage_location || "Pantry";
      document.getElementById("sg-sr-expiry").value = p.expiry_date || "";
      document.getElementById("sg-sr-expiry-reason").textContent = p.expiry_reason || "";
      document.getElementById("sg-sr-badge").textContent = p.found
        ? (p.source === "barcode_catalog" ? "Barcode Matched" : "Expiry Auto-Estimated")
        : "Barcode Scanned — Confirm Name";
    } catch (err) {
      showScanMsg(err.message || "Could not look up product.", true);
    }
  }

  async function startCamera() {
    stopCamera();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setScannerStatus("Camera not available in this browser. Upload a photo or type a barcode.");
      return;
    }

    const startBtn = document.getElementById("sg-start-cam-btn");
    const stopBtn = document.getElementById("sg-stop-cam-btn");
    const placeholder = document.getElementById("sg-camera-placeholder");

    // Path A: Native BarcodeDetector API (fast, built into Chrome/Edge/Android)
    if ("BarcodeDetector" in window) {
      try {
        const video = document.getElementById("sg-camera-video");
        mediaStream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" } },
          audio: false,
        });
        video.srcObject = mediaStream;
        await video.play();
        if (placeholder) placeholder.classList.add("hidden");
        video.classList.remove("hidden");
        if (startBtn) startBtn.classList.add("hidden");
        if (stopBtn) stopBtn.classList.remove("hidden");

        const detector = new window.BarcodeDetector({
          formats: ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "qr_code"],
        });
        scanInterval = setInterval(async function () {
          try {
            const codes = await detector.detect(video);
            if (codes && codes.length > 0 && codes[0].rawValue) {
              const code = codes[0].rawValue;
              stopCamera();
              setScannerStatus("Scanned barcode: " + code);
              lookupAndPopulate(code);
            }
          } catch (_) {}
        }, 350);
        return;
      } catch (err) {
        stopCamera();
        setScannerStatus("Camera permission denied or unavailable. Upload a photo or enter barcode below.");
        return;
      }
    }

    // Path B: Load html5-qrcode dynamically as fallback for Firefox/Safari
    try {
      const reader = document.getElementById("sg-camera-reader");
      if (placeholder) placeholder.classList.add("hidden");
      if (reader) reader.classList.remove("hidden");
      if (startBtn) startBtn.classList.add("hidden");
      if (stopBtn) stopBtn.classList.remove("hidden");

      if (!window.Html5Qrcode) {
        await new Promise(function (resolve, reject) {
          const s = document.createElement("script");
          s.src = "https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js";
          s.onload = resolve;
          s.onerror = reject;
          document.head.appendChild(s);
        });
      }
      html5QrScanner = new window.Html5Qrcode("sg-camera-reader");
      await html5QrScanner.start(
        { facingMode: "environment" },
        { fps: 10, qrbox: { width: 240, height: 150 } },
        function (decodedText) {
          stopCamera();
          setScannerStatus("Scanned barcode: " + decodedText);
          lookupAndPopulate(decodedText);
        }
      );
    } catch (_) {
      stopCamera();
      setScannerStatus("Could not start live scanner. Use Upload Photo or enter barcode below.");
    }
  }

  async function scanImageFile(file) {
    if (!file) return;
    setScannerStatus("Scanning photo...");
    // Try native BarcodeDetector on image bitmap first
    if ("BarcodeDetector" in window) {
      try {
        const bitmap = await createImageBitmap(file);
        const detector = new window.BarcodeDetector({
          formats: ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "qr_code"],
        });
        const codes = await detector.detect(bitmap);
        if (codes && codes.length > 0 && codes[0].rawValue) {
          setScannerStatus("Detected barcode: " + codes[0].rawValue);
          lookupAndPopulate(codes[0].rawValue);
          return;
        }
      } catch (_) {}
    }
    // Helpful fallback: strip extension/digits from filename to suggest product lookup
    const base = (file.name || "").replace(/\.[a-z0-9]+$/i, "").replace(/[_-]+/g, " ").trim();
    if (base && !/^(img|image|photo|dsc|pxl|screenshot)\s*\d*/i.test(base)) {
      setScannerStatus("No barcode found in photo — estimating expiry from label name: " + base);
      lookupAndPopulate(base);
    } else {
      setScannerStatus("No barcode detected in photo. Type the barcode or product name below to estimate expiry.");
      const inp = document.getElementById("sg-scan-query");
      if (inp) inp.focus();
    }
  }

  async function submitScannedProduct(target) {
    const payload = {
      target: target,
      name: document.getElementById("sg-sr-name").value.trim(),
      quantity: document.getElementById("sg-sr-qty").value,
      unit: document.getElementById("sg-sr-unit").value,
      price: document.getElementById("sg-sr-price").value || "0",
      category: document.getElementById("sg-sr-category").value,
      storage_location: document.getElementById("sg-sr-location").value,
      expiry_date: document.getElementById("sg-sr-expiry").value,
    };
    if (!payload.name) {
      showScanMsg("Please enter a product name.", true);
      return;
    }
    try {
      const res = await postJson("/api/smart/add/", payload);
      showScanMsg(res.message, false);
      setTimeout(function () {
        stopCamera();
        window.closeModal("sg-scanner-modal");
        if (location.pathname === "/shopping-list/" || location.pathname === "/inventory/" || location.pathname === "/expiry-alerts/" || location.pathname === "/") {
          location.reload();
        }
      }, 950);
    } catch (err) {
      showScanMsg(err.message || "Could not save product.", true);
    }
  }

  window.openScannerModal = function (sampleQuery) {
    window.openModal("sg-scanner-modal");
    if (sampleQuery) {
      lookupAndPopulate(sampleQuery);
    }
  };

  // Stop camera automatically when scanner modal closes
  const origCloseModal = window.closeModal;
  window.closeModal = function (id) {
    if (id === "sg-scanner-modal") stopCamera();
    if (id === "sg-voice-modal" && isListening && recognition) {
      try { recognition.stop(); } catch (_) {}
    }
    if (origCloseModal) origCloseModal(id);
  };

  // -------------------------------------------------------------------------
  // Wire up delegated click & submit events
  // -------------------------------------------------------------------------
  document.addEventListener("click", function (event) {
    const actionBtn = event.target.closest("[data-sg-action]");
    if (actionBtn) {
      const action = actionBtn.getAttribute("data-sg-action");
      if (action === "open-voice") {
        event.preventDefault();
        window.openVoiceModal();
        return;
      }
      if (action === "open-scanner") {
        event.preventDefault();
        const closeFirst = actionBtn.getAttribute("data-close-first");
        if (closeFirst) window.closeModal(closeFirst);
        window.openScannerModal();
        return;
      }
      if (action === "open-scanner-sample") {
        event.preventDefault();
        window.openScannerModal(actionBtn.getAttribute("data-sample"));
        return;
      }
    }

    const voiceSample = event.target.closest("[data-voice-sample]");
    if (voiceSample) {
      processVoiceCommand(voiceSample.getAttribute("data-voice-sample"));
      return;
    }

    const scanSample = event.target.closest("[data-scan-sample]");
    if (scanSample) {
      lookupAndPopulate(scanSample.getAttribute("data-scan-sample"));
      return;
    }

    const scanSubmit = event.target.closest("[data-scan-submit]");
    if (scanSubmit) {
      submitScannedProduct(scanSubmit.getAttribute("data-scan-submit"));
    }
  });

  function bindControls() {
    const listenBtn = document.getElementById("sg-voice-listen-btn");
    if (listenBtn) listenBtn.addEventListener("click", startOrStopListening);

    const voiceForm = document.getElementById("sg-voice-form");
    if (voiceForm) {
      voiceForm.addEventListener("submit", function (e) {
        e.preventDefault();
        const val = document.getElementById("sg-voice-input").value.trim();
        if (val) processVoiceCommand(val);
      });
    }

    const vpList = document.getElementById("sg-vp-add-list");
    if (vpList) vpList.addEventListener("click", function () { saveVoiceProduct("shopping_list"); });

    const vpStock = document.getElementById("sg-vp-add-stock");
    if (vpStock) vpStock.addEventListener("click", function () { saveVoiceProduct("inventory"); });

    const startCam = document.getElementById("sg-start-cam-btn");
    if (startCam) startCam.addEventListener("click", startCamera);

    const stopCam = document.getElementById("sg-stop-cam-btn");
    if (stopCam) stopCam.addEventListener("click", stopCamera);

    const fileInput = document.getElementById("sg-scan-file-input");
    if (fileInput) {
      fileInput.addEventListener("change", function () {
        if (fileInput.files && fileInput.files[0]) {
          scanImageFile(fileInput.files[0]);
        }
      });
    }

    const lookupForm = document.getElementById("sg-scan-lookup-form");
    if (lookupForm) {
      lookupForm.addEventListener("submit", function (e) {
        e.preventDefault();
        const val = document.getElementById("sg-scan-query").value.trim();
        if (val) lookupAndPopulate(val);
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindControls);
  } else {
    bindControls();
  }
})();
