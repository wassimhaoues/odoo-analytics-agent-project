import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { rememberDataset, rememberedDataset } from "../dataset";
import { Orb } from "./orb";
import { VoiceCall } from "./voice_call";

const KINDS = { follow_up: _t("Follow-up activity"), replenishment: _t("Draft replenishment request") };
const SOURCES = { local: _t("Odoo (local)"), pipeline: _t("Spark pipeline") };

const MOODS = {
    idle: "",
    connecting: _t("Connecting…"),
    listening: _t("Listening"),
    reading: _t("Checking the data"),
    speaking: _t("Speaking"),
};
const METRICS = {
    "events.page_view": _t("Page views"),
    "events.product_view": _t("Product views"),
    "events.click": _t("Clicks"),
    "events.search": _t("Searches"),
    "events.add_to_cart": _t("Added to cart"),
    "events.checkout_started": _t("Orders started"),
    "events.checkout_error": _t("Order errors"),
    "events.order_confirmed": _t("Orders confirmed"),
    checkout_error_ratio: _t("Order error rate"),
    search_zero_results: _t("Searches with no result"),
};

/** What one tool call found, in a few words: [label, value]. The full result is in the details. */
function finding({ tool, arguments: args, result }) {
    switch (tool) {
        case "get_metric_window": {
            const product = result.segment?.startsWith("product:") && result.segment.slice(8);
            const counted = result.metric_key === "product_view" ? _t("Views of %s", product) : _t("%s in carts", product);
            return [product ? counted : METRICS[result.metric_key], result.total?.value ?? _t("No data")];
        }
        case "list_anomalies":
            return [_t("Alerts found"), result.total];
        case "get_top_products": {
            const [first] = result.products;
            const views = result.ranked_by === "views";
            if (result.order === "least" && result.with_zero) {
                return [views ? _t("Products with no view") : _t("Products never added to cart"), result.with_zero];
            }
            const most = views ? _t("Most viewed") : _t("Most added to cart");
            const least = views ? _t("Least viewed") : _t("Least added to cart");
            const label = result.order === "least" ? least : most;
            return first
                ? [`${label}: ${first.product || first.sku}`, first[result.ranked_by]]
                : [label, _t("No data")];
        }
        case "find_products":
            return [_t("Products found"), result.total];
        case "get_sales": {
            const sales = result.simulated_sales || result;
            return [result.category ? _t("Sold: %s", result.category) : _t("Units sold"), sales.units_sold ?? "?"];
        }
        case "get_sale_order":
            return [_t("Order read"), args.order_name];
        case "get_product_availability":
            return [_t("Units in stock"), result.total?.on_hand ?? _t("Read")];
        case "get_purchase_status":
            return [_t("Purchases"), _t("Read")];
        case "propose_action":
            return [_t("Proposal to approve"), 1];
    }
    return [tool, _t("Read")];
}

/** Asks a question, shows the answer with its proof. The server does all the work (ask). */
export class AiAnalyst extends Component {
    static template = "vela_ai_agent.Analyst";
    static components = { Orb };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        // "Ask the analyst" on an alert fills in the question; the user still presses Ask
        const { question = "", dataset = rememberedDataset() } = this.props.action.params || {};
        this.state = proxy({ question, dataset, busy: false, error: "", cards: [], provider: {},
            asking: "", // the question being answered
            // The call: "" (none), "connecting", "listening" or "reading"
            call: "", heard: "", said: "", speaking: false });
        onWillStart(async () => {
            this.state.provider = await this.orm.call("vela.ai.analysis", "get_provider", []);
        });
        onWillUnmount(() => this.call?.close());
    }

    get mood() {
        if (this.state.speaking) {
            return "speaking";
        }
        return this.state.call || (this.state.busy ? "reading" : "idle");
    }

    get moodText() {
        return MOODS[this.mood];
    }

    /** The loudness that moves the orb. */
    level(mood) {
        return this.call?.level(mood) || 0;
    }

    /** The question on the screen that has no answer yet: being answered, or being said. */
    get pending() {
        return this.state.asking || (this.state.call && this.state.heard);
    }

    get current() {
        return this.pending ? null : this.state.cards[0];
    }

    get earlier() {
        return this.pending ? this.state.cards : this.state.cards.slice(1);
    }

    get stage() {
        return this.pending || this.state.cards.length ? "talk" : "hello";
    }

    chooseDataset(dataset) {
        this.state.dataset = dataset;
        rememberDataset(dataset);
    }

    async ask() {
        const question = this.state.question.trim();
        if (!question || this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        try {
            await this.answer(question);
            this.state.question = "";
        } catch (error) {
            this.state.error = error.data?.message || _t("The question could not be sent.");
        } finally {
            this.state.busy = false;
        }
    }

    /** The same path for a written and a spoken question: the server answers, the card shows it. */
    async answer(question, options = {}) {
        this.state.asking = question;
        try {
            const ids = await this.orm.call("vela.ai.analysis", "ask", [question, this.state.dataset], options);
            const card = await this.orm.call("vela.ai.analysis", "get_card", [ids]);
            this.state.cards.unshift(card);
            return card;
        } finally {
            this.state.asking = this.state.heard = "";
        }
    }

    async startCall() {
        this.state.error = "";
        this.state.heard = this.state.said = "";
        this.previous = undefined;
        this.call = new VoiceCall({
            connect: (offer) => this.orm.call("vela.ai.analysis", "start_voice", [offer]),
            answer: (question) => this.answerAloud(question),
            onState: (state) => (this.state.call = state),
            onHeard: (text) => (this.state.heard = text),
            onSaid: (text) => (this.state.said = text),
            onSpeaking: (speaking) => (this.state.speaking = speaking),
            onError: (message) => (this.state.error = message),
        });
        await this.call.start();
    }

    async answerAloud(question) {
        const card = await this.answer(question, { previous_id: this.previous, spoken: true });
        if (card.state !== "done") {
            return _t("The question was not answered: %s", card.error);
        }
        this.previous = card.id;
        return card.unverified_numbers
            ? _t("%s Tell the user to check the numbers on the screen.", card.answer)
            : card.answer;
    }

    async onKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
            ev.preventDefault();
            await this.ask();
        }
    }

    findings(card) {
        return (card.tool_trace || []).filter((step) => !step.result?.error).map(finding);
    }

    /** The answer word by word, to show it as it is said and to bring out its numbers. */
    words(card) {
        return card.answer.split(/(\s+)/).map((text) => ({
            text,
            space: !text.trim(),
            number: /\d/.test(text),
        }));
    }

    size({ answer }) {
        return answer.length < 150 ? "short" : answer.length < 340 ? "medium" : "long";
    }

    kind(proposal) {
        return KINDS[proposal.kind];
    }

    source(card) {
        return SOURCES[card.source];
    }

    date(value) {
        return formatDateTime(deserializeDateTime(value));
    }

    json(value) {
        return JSON.stringify(value, null, 2);
    }

    open(model, ids, name) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name,
            res_model: model,
            ...(ids.length === 1
                ? { res_id: ids[0], views: [[false, "form"]] }
                : { domain: [["id", "in", ids]], views: [[false, "list"], [false, "form"]] }),
        });
    }
}

registry.category("actions").add("vela_ai_agent.analyst", AiAnalyst);
