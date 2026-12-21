// Exercise the generated local report with networking disabled.
const { chromium } = require('playwright');
const { pathToFileURL } = require('node:url');
const assert = require('node:assert/strict');

async function check() {
  const browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
  try {
    const page = await browser.newPage({offline:true});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(pathToFileURL(process.argv[2]).href);
    const values = selector => page.locator(selector).allTextContents();
    assert.deepEqual(await values('strong'), ['#8', 'Gap']);
    assert.deepEqual(await values('.uniform'), ['Uniform #12', 'Uniform #13']);
    assert.equal(await page.locator('.unsupported').count(), 3);
    assert.equal(await page.locator('.wrong').count(), 36);
    await page.locator('.brake').last().click();
    assert.equal(await page.locator('#time').innerText(), '-100 ms');
    assert.equal(await page.locator('strong').last().innerText(), '#12');
    assert.match(await page.locator('.reading').last().innerText(), /55% brake · 0 ms old/);
    await page.locator('#zero').click();
    await page.locator('#next').click();
    assert.equal(await page.locator('#time').innerText(), '+20 ms');
    await page.locator('#seek').press('Home');
    assert.equal(await page.locator('#prev').isDisabled(), true);
    await page.locator('#seek').press('End');
    assert.equal(await page.locator('#next').isDisabled(), true);
    await page.setViewportSize({width:360,height:740});
    await page.locator('#zero').click();
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
check().catch(error => { console.error(error); process.exitCode=1; });
