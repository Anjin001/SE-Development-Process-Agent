import { expect, test } from "@playwright/test";

const PROJECT_ID = process.env.E2E_PROJECT_ID ?? "016087e00e864a69a9b11baf68329d1d";

test("project list renders real workbench data", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "项目" })).toBeVisible();
  await expect(page.locator(".project-card").first()).toBeVisible();
  await expect(page.locator(".project-card").filter({ hasText: "delivery" }).first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("plan page shows DAG and task contract", async ({ page }) => {
  await page.goto(`/projects/${PROJECT_ID}?tab=plan`);
  await expect(page.getByText(/PLAN-01/)).toBeVisible();
  await expect(page.locator(".react-flow__node")).toHaveCount(3);
  await expect(page.locator(".react-flow__node").filter({ hasText: "实现单文件静态页面" })).toBeVisible();
  await expect(page.locator("td").filter({ hasText: "tests/site.test.mjs" })).toBeVisible();
});

test("run page shows checks and events", async ({ page }) => {
  await page.goto(`/projects/${PROJECT_ID}?tab=run`);
  await expect(page.getByText("RUN-26")).toBeVisible();
  await expect(page.getByText("done").first()).toBeVisible();
});

test("delivery page lists release files", async ({ page }) => {
  await page.goto(`/projects/${PROJECT_ID}?tab=delivery`);
  await expect(page.getByText("DELIVERY", { exact: true })).toBeVisible();
  await expect(page.getByText("source.zip", { exact: true })).toBeVisible();
});

test("create requirement form posts and navigates", async ({ page }) => {
  await page.route("**/api/v2/projects", async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        summary: {
          id: "new-project", title: "新需求", status: "running", stage: "groups",
          activity: "已接收", updated_at: "刚刚",
        },
        requirement: "新需求", spec: {}, plan: null, run: null, delivery: null,
      }),
    });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "新建需求" }).click();
  await page.getByPlaceholder(/描述你要交付的软件/).fill("做一个新页面");
  await page.getByRole("button", { name: "开始" }).click();
  await expect(page).toHaveURL(/\/projects\/new-project/);
});
