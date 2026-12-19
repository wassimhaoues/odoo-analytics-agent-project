import { browser } from "@web/core/browser/browser";

const KEY = "vela_ai_agent.dataset";

/** "real" or "demo": the last choice of this browser, shared by the Overview and the analyst. */
export function rememberedDataset() {
    return browser.localStorage.getItem(KEY) === "demo" ? "demo" : "real";
}

export function rememberDataset(dataset) {
    browser.localStorage.setItem(KEY, dataset);
}
