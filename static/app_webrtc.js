class RealtimeDemo {
    constructor() {
        this.pc = null;

        this.isConnected = false;
        this.isMuted = false;
        this.isCapturing = false;

        this.audioContext = null;
        this.captureSource = null;
        this.captureNode = null;
        this.stream = null;

        this.sessionId = this.generateSessionId();

        this.isPlayingAudio = false;
        this.playbackAudioContext = null;
        this.playbackNode = null;
        this.playbackInitPromise = null;
        this.pendingPlaybackChunks = [];
        this.playbackFadeSec = 0.17;

        this.dataChannel = null;

        this.messageNodes = new Map();
        this.seenItemIds = new Set();

        this.initializeElements();
        this.setupEventListeners();
    }

    initializeElements() {
        this.connectBtn = document.getElementById('connectBtn');
        this.muteBtn = document.getElementById('muteBtn');
        this.imageBtn = document.getElementById('imageBtn');
        this.imageInput = document.getElementById('imageInput');
        this.imagePrompt = document.getElementById('imagePrompt');
        this.status = document.getElementById('status');
        this.messagesContent = document.getElementById('messagesContent');
        this.eventsContent = document.getElementById('eventsContent');
        this.toolsContent = document.getElementById('toolsContent');
    }

    setupEventListeners() {
        this.connectBtn.onclick = () => {
            this.isConnected ? this.disconnect() : this.connect();
        };

        this.muteBtn.onclick = () => this.toggleMute();

        this.imageBtn.onclick = (e) => {
            e.preventDefault();
            this.imageInput.click();
        };

        this.imageInput.onchange = async (e) => {
            const file = e.target.files?.[0];
            if (!file) return;
            await this.handlePickedFile(file);
            this.imageInput.value = "";
        };
    }

    generateSessionId() {
        return 'session_' + Math.random().toString(36).slice(2, 11);
    }

    async connect() {
        try {
            const res = await fetch("/aiflow/api/webrtc/session", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ session_id: this.sessionId })
            });

            const config = await res.json();

            this.pc = new RTCPeerConnection({
                iceServers: config.ice_servers
            });

            this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });

            this.stream.getTracks().forEach(t => this.pc.addTrack(t, this.stream));

            this.pc.ontrack = (event) => {
                const audio = new Audio();
                audio.srcObject = event.streams[0];
                audio.autoplay = true;
                audio.play();
            };

            this.dataChannel = this.pc.createDataChannel("events");

            this.dataChannel.onmessage = (event) => {
                const data = JSON.parse(event.data);
                this.handleRealtimeEvent(data);
            };

            this.pc.onicecandidate = (event) => {
                if (!event.candidate) return;

                fetch("/aiflow/api/webrtc/signal", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        session_id: this.sessionId,
                        type: "ice",
                        candidate: event.candidate
                    })
                });
            };

            const offer = await this.pc.createOffer();
            await this.pc.setLocalDescription(offer);

            const answerRes = await fetch("/aiflow/api/webrtc/offer", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    session_id: this.sessionId,
                    offer
                })
            });

            const answer = await answerRes.json();
            await this.pc.setRemoteDescription(answer);

            this.isConnected = true;
            this.updateConnectionUI();

            this.startContinuousCapture();

        } catch (err) {
            console.error("connect error:", err);
        }
    }

    disconnect() {
        if (this.pc) {
            this.pc.close();
            this.pc = null;
        }

        if (this.stream) {
            this.stream.getTracks().forEach(t => t.stop());
            this.stream = null;
        }

        this.isConnected = false;
        this.updateConnectionUI();
    }

    updateConnectionUI() {
        this.connectBtn.textContent = this.isConnected ? "Disconnect" : "Connect";
        this.status.textContent = this.isConnected ? "Connected" : "Disconnected";
        this.muteBtn.disabled = !this.isConnected;
    }

    toggleMute() {
        this.isMuted = !this.isMuted;
        this.muteBtn.textContent = this.isMuted ? "Mic Off" : "Mic On";
    }

    sendMessage(msg) {
        if (!this.dataChannel || this.dataChannel.readyState !== "open") return;
        this.dataChannel.send(typeof msg === "string" ? msg : JSON.stringify(msg));
    }

    async handlePickedFile(file) {
        const dataUrl = await this.readFileAsDataURL(file);
        const prompt = this.imagePrompt?.value || "";

        if (this.dataChannel?.readyState === "open") {
            this.stopAudioPlayback();

            this.sendMessage({ type: "interrupt" });

            const id = "img_" + Math.random().toString(36).slice(2);
            const CHUNK = 60000;

            this.sendMessage({ type: "image_start", id, text: prompt });

            for (let i = 0; i < dataUrl.length; i += CHUNK) {
                this.sendMessage({
                    type: "image_chunk",
                    id,
                    chunk: dataUrl.slice(i, i + CHUNK)
                });
            }

            this.sendMessage({ type: "image_end", id });
        }

        this.addImageMessage("user", dataUrl, prompt);
    }

    readFileAsDataURL(file) {
        return new Promise((res, rej) => {
            const r = new FileReader();
            r.onload = () => res(r.result);
            r.onerror = rej;
            r.readAsDataURL(file);
        });
    }

    async startContinuousCapture() {
        if (!this.isConnected || this.isCapturing) return;

        this.stream = await navigator.mediaDevices.getUserMedia({
            audio: { sampleRate: 24000, channelCount: 1 }
        });

        this.audioContext = new AudioContext({ sampleRate: 24000 });

        await this.audioContext.audioWorklet.addModule("/static/audio-recorder.worklet.js");

        this.captureSource = this.audioContext.createMediaStreamSource(this.stream);
        this.captureNode = new AudioWorkletNode(this.audioContext, "pcm-recorder");

        this.captureNode.port.onmessage = (event) => {
            if (this.isMuted) return;

            const chunk = event.data;
            if (!chunk) return;

            this.sendMessage({
                type: "audio",
                data: Array.from(chunk)
            });
        };

        this.captureSource.connect(this.captureNode);
        this.captureNode.connect(this.audioContext.destination);

        this.isCapturing = true;
    }

    handleRealtimeEvent(event) {
        this.addRawEvent(event);

        switch (event.type) {
            case "audio":
                this.playAudio(event.audio);
                break;

            case "turn_ended":
                if (event.input_text) this.addMessage("user", event.input_text);
                if (event.output_text) this.addMessage("assistant", event.output_text);
                break;
        }
    }

    addMessage(role, text) {
        const div = document.createElement("div");
        div.className = "message " + role;

        const bubble = document.createElement("div");
        bubble.className = "bubble";
        bubble.textContent = text;

        div.appendChild(bubble);
        this.messagesContent.appendChild(div);
        this.scrollToBottom();
    }

    addImageMessage(role, url, caption = "") {
        const div = document.createElement("div");
        div.className = "message " + role;

        const bubble = document.createElement("div");
        const img = document.createElement("img");
        img.src = url;
        img.style.maxWidth = "220px";

        bubble.appendChild(img);

        if (caption) {
            const cap = document.createElement("div");
            cap.textContent = caption;
            bubble.appendChild(cap);
        }

        div.appendChild(bubble);
        this.messagesContent.appendChild(div);
        this.scrollToBottom();
    }

    addRawEvent(event) {
        const div = document.createElement("pre");
        div.textContent = JSON.stringify(event, null, 2);
        this.eventsContent.appendChild(div);
    }

    scrollToBottom() {
        this.messagesContent.scrollTop = this.messagesContent.scrollHeight;
    }

    stopAudioPlayback() {
        this.pendingPlaybackChunks = [];
        if (this.playbackNode) {
            this.playbackNode.port.postMessage({ type: "stop" });
        }
    }

    async playAudio(audioBase64) {
        const bin = atob(audioBase64);
        const arr = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) {
            arr[i] = bin.charCodeAt(i);
        }
        const int16 = new Int16Array(arr.buffer);

        this.pendingPlaybackChunks.push(int16);
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new RealtimeDemo();
});

