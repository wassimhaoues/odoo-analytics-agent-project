import { Component, onMounted, onWillUnmount, signal, t, useProps } from "@odoo/owl";

const MINT = [111, 224, 202];
const AMBER = [255, 193, 77];
// For each mood: how much the orb moves, its color, and whether it follows a voice
const MOODS = {
    idle: [0.22, MINT, false],
    connecting: [0.3, AMBER, false],
    listening: [0.35, AMBER, true],
    reading: [0.4, MINT, false],
    speaking: [0.5, MINT, true],
};

/** The voice of the analyst: a light that listens, thinks and speaks. Decoration only. */
export class Orb extends Component {
    static template = "vela_ai_agent.Orb";
    props = useProps({ mood: t.string(), level: t.function() });
    canvas = signal.ref();

    setup() {
        this.level = 0.2;
        this.color = [...MINT];
        this.still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        onMounted(() => {
            this.context = this.canvas().getContext("2d");
            this.draw(0);
        });
        onWillUnmount(() => {
            cancelAnimationFrame(this.frame);
            clearTimeout(this.timer);
        });
    }

    draw(time) {
        const [base, target, follows] = MOODS[this.props.mood];
        const reading = this.props.mood === "reading";
        const goal = follows ? Math.min(1, base + this.props.level(this.props.mood) * 0.9) : base;
        this.level += (goal - this.level) * 0.12;
        this.color = this.color.map((value, i) => value + (target[i] - value) * 0.05);
        const rgb = this.color.map(Math.round).join();
        this.paint(this.context, this.still ? 0 : time, rgb, reading);
        if (this.still) {
            // No movement: only the color changes with the mood
            this.timer = setTimeout(() => this.draw(0), 250);
        } else {
            this.frame = requestAnimationFrame((now) => this.draw(now));
        }
    }

    paint(ctx, time, rgb, reading) {
        const level = this.level;
        ctx.clearRect(0, 0, 1000, 1000);
        ctx.save();
        ctx.translate(500, 500);
        const halo = ctx.createRadialGradient(0, 0, 60, 0, 0, 480);
        halo.addColorStop(0, `rgba(${rgb},.38)`);
        halo.addColorStop(1, `rgba(${rgb},0)`);
        ctx.fillStyle = halo;
        ctx.fillRect(-500, -500, 1000, 1000);

        ctx.globalCompositeOperation = "lighter";
        for (let ring = 0; ring < 6; ring++) {
            ctx.beginPath();
            for (let i = 0; i <= 120; i++) {
                const angle = (i / 120) * Math.PI * 2;
                const wave =
                    Math.sin(angle * 3 + time / 700 + ring * 1.1) * 0.5 +
                    Math.sin(angle * 5 - time / 520 + ring * 2.3) * 0.3 +
                    Math.sin(angle * 2 + time / 900 - ring) * 0.4;
                const radius = 190 + ring * 9 + wave * level * (58 + ring * 13);
                ctx.lineTo(Math.cos(angle) * radius, Math.sin(angle) * radius);
            }
            ctx.closePath();
            ctx.fillStyle = `rgba(${rgb},.07)`;
            ctx.fill();
            ctx.lineWidth = ring ? 3 : 6;
            ctx.strokeStyle = `rgba(${rgb},${0.8 - ring * 0.1})`;
            ctx.stroke();
        }

        ctx.globalCompositeOperation = "source-over";
        const ball = ctx.createRadialGradient(-50, -70, 10, 0, 0, 175);
        ball.addColorStop(0, "#fff");
        ball.addColorStop(0.5, `rgb(${rgb})`);
        ball.addColorStop(1, `rgba(${rgb},.75)`);
        ctx.fillStyle = ball;
        ctx.beginPath();
        ctx.arc(0, 0, 165 + level * 14, 0, 7);
        ctx.fill();

        ctx.fillStyle = "#072127";
        for (let bar = 0; bar < 7; bar++) {
            const middle = 1 - Math.abs(bar - 3) / 4.6;
            const height = reading
                ? 16 + 14 * Math.sin(time / 170 - bar * 0.8)
                : 14 + level * 150 * middle * (0.45 + 0.55 * Math.abs(Math.sin(time / 130 + bar * 1.7)));
            const half = Math.abs(height) / 2 + 6;
            ctx.beginPath();
            ctx.roundRect(-99 + bar * 30, -half, 17, half * 2, 9);
            ctx.fill();
        }
        ctx.restore();
    }
}
