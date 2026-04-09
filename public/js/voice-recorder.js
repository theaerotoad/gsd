class VoiceRecorder {
    constructor() {
        this.myvad = null;
        this.isListening = false;
    }

    async start(onTextTranscribed, onStatusChange = null) {
        if (this.isListening) return;

        if (!window.vad) {
            console.error("VAD library not loaded yet.");
            return;
        }

        const endpoint = localStorage.getItem('whisper_endpoint') || 'http://127.0.0.1:8080/v1/audio/transcriptions';

        try {
            if (onStatusChange) onStatusChange('initializing');
            this.updateUI(true);

            this.myvad = await window.vad.MicVAD.new({
                redemptionMs: 1400,
                positiveSpeechThreshold: 0.5,
                negativeSpeechThreshold: 0.35,
                onSpeechStart: () => {
                    if (onStatusChange) onStatusChange('speaking');
                },
                onSpeechEnd: async (audio) => {
                    if (onStatusChange) onStatusChange('processing');
                    this.updateUI(true, true); // Processing pulse indicator
                    const wavBlob = this.encodeWAV(audio, 16000);
                    const text = await this.transcribe(wavBlob, endpoint);
                    if (text && onTextTranscribed) {
                        onTextTranscribed(text);
                    }
                    this.stop(); // Stop listening after one command for quick add
                },
                onnxWASMBasePath: "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/",
                baseAssetPath: "https://cdn.jsdelivr.net/npm/@ricky0123/vad-web@0.0.29/dist/",
            });

            this.myvad.start();
            this.isListening = true;
            if (onStatusChange) onStatusChange('listening');

        } catch (err) {
            console.error("VAD Error", err);
            this.stop();
            if (onStatusChange) onStatusChange('error');
        }
    }

    stop() {
        if (this.myvad) {
            this.myvad.pause();
            this.myvad.destroy();
            this.myvad = null;
        }
        this.isListening = false;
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
            formData.append('endpoint', endpoint); // Send endpoint to our proxy

            const response = await fetch('/api/transcribe', {
                method: 'POST',
                body: formData,
            });

            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (data.text) {
                let cleanText = data.text.replace(/\[.*?\]/g, '').trim();
                // Strip trailing punctuation (periods, commas, question marks, exclamation points)
                cleanText = cleanText.replace(/[.,?!]+$/, '');
                // Ensure it's a single line by converting all newlines to spaces
                cleanText = cleanText.replace(/\n/g, ' ');
                return cleanText;
            }
            return null;
        } catch (error) {
            console.error("Transcription error:", error);
            return null;
        }
    }
}

export default new VoiceRecorder();
