class VoiceRecorder {
    constructor() {
        this.myvad = null;
        this.isListening = false;
        this.isProcessing = false;
        this.audioCtx = null;
        this.stream = null;
        this.processor = null;
        this.fullBuffer = [];
        this.endpoint = '';
        this.onTextTranscribed = null;
        this.onStatusChange = null;
    }

    playSound(filename) {
        const audio = new Audio(filename);
        audio.play().catch(e => console.warn("Audio play failed:", e));
    }

    async start(onTextTranscribed, onStatusChange = null) {
        if (this.isListening) return;

        if (!window.vad) {
            console.error("VAD library not loaded yet.");
            return;
        }

        this.endpoint = localStorage.getItem('whisper_endpoint') || 'http://127.0.0.1:8080/v1/audio/transcriptions';
        this.onTextTranscribed = onTextTranscribed;
        this.onStatusChange = onStatusChange;
        this.fullBuffer = [];
        this.isProcessing = false;

        try {
            if (this.onStatusChange) this.onStatusChange('initializing');
            this.updateUI(true);

            const AudioContextClass = window.AudioContext || window.webkitAudioContext;
            this.audioCtx = new AudioContextClass({ sampleRate: 16000 });
            this.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 16000, echoCancellation: true, noiseSuppression: true } });

            // Setup a manual buffer. This allows us to harvest the audio if the user clicks 
            // the Stop button manually before VAD detects a natural silence breakpoint.
            this.processor = this.audioCtx.createScriptProcessor(4096, 1, 1);
            this.processor.onaudioprocess = (e) => {
                if (this.isListening && !this.isProcessing) {
                    this.fullBuffer.push(new Float32Array(e.inputBuffer.getChannelData(0)));
                }
            };
            const source = this.audioCtx.createMediaStreamSource(this.stream);
            const gainNode = this.audioCtx.createGain();
            gainNode.gain.value = 0; // Prevent feedback loop
            source.connect(this.processor);
            this.processor.connect(gainNode);
            gainNode.connect(this.audioCtx.destination);

            this.myvad = await window.vad.MicVAD.new({
                stream: this.stream, // Feed the same stream to VAD
                redemptionMs: 1400,
                positiveSpeechThreshold: 0.5,
                negativeSpeechThreshold: 0.35,
                onSpeechStart: () => {
                    if (this.onStatusChange) this.onStatusChange('speaking');
                },
                onSpeechEnd: async (audio) => {
                    if (this.isProcessing) return;
                    this.isProcessing = true;
                    this.playSound('dink.wav');
                    
                    if (this.onStatusChange) this.onStatusChange('processing');
                    this.updateUI(true, true); 
                    const wavBlob = this.encodeWAV(audio, 16000);
                    const text = await this.transcribe(wavBlob, this.endpoint);
                    if (text && this.onTextTranscribed) {
                        this.onTextTranscribed(text);
                    }
                    this.stop(); 
                },
                onnxWASMBasePath: "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/",
                baseAssetPath: "https://cdn.jsdelivr.net/npm/@ricky0123/vad-web@0.0.29/dist/",
            });

            this.myvad.start();
            this.isListening = true;
            this.playSound('dink.wav');
            if (this.onStatusChange) this.onStatusChange('listening');

        } catch (err) {
            console.error("VAD Error", err);
            this.stop();
            if (this.onStatusChange) this.onStatusChange('error');
        }
    }

    async stopAndProcess() {
        if (!this.isListening || this.isProcessing) return;
        this.isProcessing = true;
        this.playSound('dink.wav');
        
        if (this.onStatusChange) this.onStatusChange('processing');
        this.updateUI(true, true);
        
        let totalSamples = 0;
        for (let b of this.fullBuffer) totalSamples += b.length;
        
        if (totalSamples > 0) {
            const merged = new Float32Array(totalSamples);
            let offset = 0;
            for (let b of this.fullBuffer) {
                merged.set(b, offset);
                offset += b.length;
            }
            const wavBlob = this.encodeWAV(merged, 16000);
            const text = await this.transcribe(wavBlob, this.endpoint);
            if (text && this.onTextTranscribed) {
                this.onTextTranscribed(text);
            }
        }
        
        this.stop();
    }

    stop() {
        if (this.myvad) {
            this.myvad.pause();
            this.myvad.destroy();
            this.myvad = null;
        }
        if (this.processor) {
            this.processor.disconnect();
            this.processor = null;
        }
        if (this.stream) {
            this.stream.getTracks().forEach(t => t.stop());
            this.stream = null;
        }
        if (this.audioCtx) {
            this.audioCtx.close();
            this.audioCtx = null;
        }
        this.isListening = false;
        this.isProcessing = false;
        this.updateUI(false);
    }

    updateUI(isListening, isProcessing = false) {
        const btn = document.getElementById('btn-mic');
        const indicator = document.getElementById('mic-active-indicator');
        if (btn && indicator) {
            if (isListening) {
                btn.classList.add('bg-red-100', 'dark:bg-red-900/30', 'text-red-500');
                indicator.classList.remove('hidden');
                
                if (isProcessing) {
                    indicator.classList.remove('bg-red-500');
                    indicator.classList.add('bg-yellow-500');
                } else {
                    indicator.classList.add('bg-red-500');
                    indicator.classList.remove('bg-yellow-500');
                }
            } else {
                btn.classList.remove('bg-red-100', 'dark:bg-red-900/30', 'text-red-500');
                indicator.classList.add('hidden');
                indicator.classList.add('bg-red-500');
                indicator.classList.remove('bg-yellow-500');
            }
        }
    }

    encodeWAV(samples, sampleRate) {
        const buffer = new ArrayBuffer(44 + samples.length * 2);
        const view = new DataView(buffer);
        function writeString(view, offset, string) {
            for (let i = 0; i < string.length; i++) view.setUint8(offset + i, string.charCodeAt(i));
        }
        writeString(view, 0, 'RIFF');
        view.setUint32(4, 36 + samples.length * 2, true);
        writeString(view, 8, 'WAVE');
        writeString(view, 12, 'fmt ');
        view.setUint32(16, 16, true);
        view.setUint16(20, 1, true);
        view.setUint16(22, 1, true);
        view.setUint32(24, sampleRate, true);
        view.setUint32(28, sampleRate * 2, true);
        view.setUint16(32, 2, true);
        view.setUint16(34, 16, true);
        writeString(view, 36, 'data');
        view.setUint32(40, samples.length * 2, true);
        let offset = 44;
        for (let i = 0; i < samples.length; i++, offset += 2) {
            const s = Math.max(-1, Math.min(1, samples[i]));
            view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
        }
        return new Blob([view], { type: 'audio/wav' });
    }

    async transcribe(audioBlob, endpoint) {
        try {
            const modelName = localStorage.getItem('whisper_model') || 'whisper';
            const formData = new FormData();
            formData.append('file', audioBlob, 'audio.wav');
            formData.append('model', modelName); 
            formData.append('response_format', 'json');
            formData.append('endpoint', endpoint);

            const response = await fetch('/api/transcribe', {
                method: 'POST',
                body: formData,
            });

            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (data.text) {
                let cleanText = data.text.replace(/\[.*?\]/g, '').trim();
                // Strip leading non-alphanumeric characters (like "- " or "* ")
                cleanText = cleanText.replace(/^[^\p{L}\p{N}]+/u, '');
                // Strip trailing punctuation (periods, commas, question marks, exclamation points)
                cleanText = cleanText.replace(/[.,?!]+$/, '');
                // Ensure it's a single line by converting all newlines to spaces
                cleanText = cleanText.replace(/\n/g, ' ');
                return cleanText.trim();
            }
            return null;
        } catch (error) {
            console.error("Transcription error:", error);
            return null;
        }
    }
}

export default new VoiceRecorder();