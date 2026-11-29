import { test, expect } from "@playwright/test";

const home = "/pyxel/user-examples/";

test.beforeEach(async ({ context }) => {
  // These cases check the shared page's adapter. Real Pyxel startup is checked separately.
  await context.route("**/pyxel/*/pyxel.js", (route) =>
    route.fulfill({
      contentType: "text/javascript",
      body: 'customElements.define("pyxel-play", class extends HTMLElement {});',
    }),
  );
});

test("one shared page selects the recorded runtime, packages, and input mode", async ({
  page,
}) => {
  for (const [id, runtime, gamepad, packages] of [
    [192, "3.0.5", null, null],
    [211, "3.0.5", "enabled", null],
    [224, "3.0.5", "enabled", "numpy"],
    [164, "2.9.9", null, null],
  ]) {
    await page.goto(`${home}play/?app=${id}`);
    const player = page.locator("pyxel-play");
    await expect(player).toHaveCount(1);
    await expect(player).toHaveAttribute("root", "../apps");
    await expect(player).toHaveAttribute("name", `${id}.pyxapp`);
    expect(await player.getAttribute("gamepad")).toBe(gamepad);
    expect(await player.getAttribute("packages")).toBe(packages);
    await expect(
      page.locator(`script[src="/pyxel/${runtime}/pyxel.js"]`),
    ).toHaveCount(1);
    await expect(page.locator("#message")).toHaveCount(0);
  }
});

test("invalid selections do not load a runtime or an arbitrary file", async ({
  page,
}) => {
  for (const query of [
    "",
    "?app=",
    "?app=9999",
    "?app=192mt",
    "?app=0192",
    "?app=../192",
    "?app=__proto__",
    "?app=192&app=211",
    "?app=192&gamepad=enabled",
  ]) {
    await page.goto(`${home}play/${query}`);
    await expect(page.locator("#message")).toContainText(
      "This app is not available.",
    );
    await expect(page.locator("pyxel-play")).toHaveCount(0);
    await expect(page.locator('script[src$="/pyxel.js"]')).toHaveCount(0);
    await expect(
      page.getByRole("link", { name: "Browse the gallery" }),
    ).toHaveAttribute("href", "../");
  }
});

test("a runtime load failure leaves a retry message", async ({ page }) => {
  await page.route("**/pyxel/*/pyxel.js", (route) => route.abort());
  await page.goto(`${home}play/?app=192`);
  await expect(page.locator("#message")).toHaveText(
    "Could not load Pyxel. Reload the page to try again.",
  );
  await expect(page.locator("pyxel-play")).toHaveCount(0);
});
