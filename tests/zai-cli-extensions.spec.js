import { test, expect } from "@playwright/test";

test("zai advertises the extension preview and public catalog in both languages", async ({ page, browserName }) => {
  test.skip(browserName !== "chromium", "zai detail pages include videos that headless WebKit cannot instantiate");
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const [locale, title, preview, catalog, follow] of [
    ["en", "Extensions", "A compatible zai build is required", "Browse the extension catalog", "Follow the extension host preview"],
    ["zh-CN", "扩展", "需要兼容的 zai 构建", "浏览扩展目录", "查看扩展宿主预览进展"],
  ]) {
    await page.goto(`/apps/app/?id=zai-cli&lang=${locale}#extensions`);
    const section = page.getByRole("region", { name: title, exact: true });
    await expect(section).toBeVisible();
    await expect(section).toContainText(preview);
    await expect(section.getByRole("link", { name: catalog })).toHaveAttribute("href", "https://github.com/phoenixzqy/zai-extensions");
    await expect(section.getByRole("link", { name: follow })).toHaveAttribute("href", "https://github.com/phoenixzqy/zai-cli/pull/665");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
});
