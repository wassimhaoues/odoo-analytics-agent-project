import { _t } from "@web/core/l10n/translation";

const QUIET_MS = 600; // no new word for this long: the question is complete
const MAX_WAIT_MS = 3000;
const CLOSE_MS = 3000;
const CHECK_MS = 5000;
const LEVEL_MS = 100;
const SPEAKING_LEVEL = 0.04;
const SPEAKING_HOLD_MS = 700; // a short breath is not the end of the sentence
// Every minute is paid: an abandoned call ends by itself
const MAX_SILENCE_MS = 2 * 60 * 1000;
const MAX_CALL_MS = 10 * 60 * 1000;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * One voice conversation with GPT-Live over WebRTC. It speaks and listens; when it needs an
 * answer ("delegation"), we give the words it heard to `answer` and it says the result.
 * `on` holds the callbacks: connect, answer, onState, onHeard, onSaid, onSpeaking, onError.
 */
export class VoiceCall {
    constructor(on) {
        this.on = on;
        this.heard = ""; // what the user said since the last question
        this.said = "";
        this.lastWord = 0;
        this.queue = Promise.resolve();
        this.waiting = 0;
        this.closed = false;
        this.meters = {};
    }

    async start() {
        this.on.onState("connecting");
        try {
            this.microphone = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch {
            this.fail(_t("The microphone is not available. Allow it in the browser, or write your question."));
            return;
        }
        try {
            await this.connect();
        } catch (error) {
            this.fail(error.data?.message || _t("The voice could not start."));
        }
    }

    async connect() {
        if (this.closed) {
            return this.release(); // ended while the browser was asking for the microphone
        }
        this.measure("listening", this.microphone);
        this.levelTimer = setInterval(() => this.checkSpeaking(), LEVEL_MS);
        this.peer = new RTCPeerConnection();
        this.audio = new Audio();
        this.audio.autoplay = true;
        this.peer.addEventListener("track", (ev) => {
            this.audio.srcObject = new MediaStream([ev.track]);
            this.measure("speaking", this.audio.srcObject);
        });
        this.peer.addEventListener("connectionstatechange", () => {
            if (this.peer.connectionState === "failed") {
                this.fail(_t("The voice connection was lost."));
            }
        });
        for (const track of this.microphone.getAudioTracks()) {
            this.peer.addTrack(track, this.microphone);
        }
        this.channel = this.peer.createDataChannel("oai-events");
        this.channel.addEventListener("message", (ev) => this.onEvent(JSON.parse(ev.data)));
        this.channel.addEventListener("close", () => this.release());

        await this.peer.setLocalDescription(await this.peer.createOffer());
        await this.iceGathered();
        const { sdp } = await this.on.connect(this.peer.localDescription.sdp);
        if (!this.closed) {
            await this.peer.setRemoteDescription({ type: "answer", sdp });
        }
    }

    /** Follow the loudness of a stream, for the picture only: the call works without it. */
    measure(name, stream) {
        try {
            this.sound ||= new AudioContext();
            const analyser = this.sound.createAnalyser();
            analyser.fftSize = 512;
            this.sound.createMediaStreamSource(stream).connect(analyser);
            this.meters[name] = { analyser, samples: new Uint8Array(analyser.fftSize) };
        } catch {
            delete this.meters[name];
        }
    }

    /** Loudness from 0 to 1 of the user ("listening") or of the voice ("speaking"). */
    level(name) {
        const meter = this.meters[name];
        if (!meter) {
            return 0;
        }
        meter.analyser.getByteTimeDomainData(meter.samples);
        const squares = meter.samples.reduce((sum, sample) => sum + ((sample - 128) / 128) ** 2, 0);
        return Math.min(1, Math.sqrt(squares / meter.samples.length) * 4);
    }

    checkSpeaking() {
        if (this.level("speaking") > SPEAKING_LEVEL) {
            this.lastSound = Date.now();
        }
        const speaking = Date.now() - (this.lastSound || 0) < SPEAKING_HOLD_MS;
        if (speaking !== this.speaking) {
            this.speaking = speaking;
            this.on.onSpeaking(speaking);
        }
    }

    async iceGathered() {
        const limit = Date.now() + MAX_WAIT_MS;
        while (this.peer.iceGatheringState !== "complete" && Date.now() < limit) {
            await sleep(50);
        }
    }

    onEvent(event) {
        switch (event.type) {
            case "session.started":
                this.started = this.lastWord = Date.now();
                this.timer = setInterval(() => this.checkTime(), CHECK_MS);
                this.on.onState("listening");
                break;
            case "session.input_transcript.delta":
                this.lastWord = Date.now();
                this.heard += event.delta;
                this.said = ""; // a new turn: the next words of the voice start a new line
                this.on.onHeard(this.heard);
                break;
            case "session.output_transcript.delta":
                this.lastWord = Date.now();
                this.said += event.delta;
                this.on.onSaid(this.said);
                break;
            case "session.delegation.created":
                // One at a time: a follow-up needs the answer before it
                this.waiting++;
                this.queue = this.queue.then(() => this.delegate(event.delegation.id));
                break;
            case "session.closed":
                this.release();
                break;
            case "error":
                this.on.onError(_t("The voice reported a problem: %s", event.error.code || event.error.type));
                break;
        }
    }

    async delegate(id) {
        // The words can arrive after the request
        const limit = Date.now() + MAX_WAIT_MS;
        while ((!this.heard.trim() || Date.now() - this.lastWord < QUIET_MS) && Date.now() < limit) {
            await sleep(100);
        }
        const question = this.heard.trim().slice(-1000);
        this.heard = "";
        let result = _t("No new question was heard. If the user is waiting, ask them to repeat it.");
        if (question && !this.closed) {
            this.on.onState("reading");
            try {
                result = await this.on.answer(question);
            } catch (error) {
                result = _t("The question could not be answered.");
                this.on.onError(error.data?.message || result);
            }
        }
        this.waiting--;
        this.lastWord = Date.now();
        if (!this.closed) {
            this.on.onState(this.waiting ? "reading" : "listening");
            this.send({
                // commentary is said aloud, thinking is only known
                type: question ? "session.commentary.append" : "session.thinking.append",
                delegation_id: id,
                content: result,
            });
        }
    }

    checkTime() {
        const now = Date.now();
        const silent = !this.waiting && now - this.lastWord > MAX_SILENCE_MS;
        if (silent || now - this.started > MAX_CALL_MS) {
            this.close();
        }
    }

    send(event) {
        if (this.channel?.readyState === "open") {
            this.channel.send(JSON.stringify({ event_id: crypto.randomUUID(), ...event }));
        }
    }

    /** Ask OpenAI to end the session (and the bill), then free the microphone. */
    close() {
        if (this.closed) {
            return;
        }
        this.closed = true;
        this.microphone?.getTracks().forEach((track) => track.stop());
        if (this.channel?.readyState === "open") {
            this.send({ type: "session.close" });
            setTimeout(() => this.release(), CLOSE_MS); // if session.closed never comes
        } else {
            this.release();
        }
        this.on.onState("");
    }

    fail(message) {
        this.on.onError(message);
        this.release();
    }

    release() {
        if (this.released) {
            return;
        }
        this.released = this.closed = true;
        clearInterval(this.timer);
        clearInterval(this.levelTimer);
        this.sound?.close();
        this.meters = {};
        this.on.onSpeaking(false);
        this.microphone?.getTracks().forEach((track) => track.stop());
        this.peer?.close();
        if (this.audio) {
            this.audio.srcObject = null;
        }
        this.on.onState("");
    }
}
