// The CDR generates links after the product and format are selected.
import { existsSync, mkdirSync } from 'node:fs';
import { chromium } from 'playwright';

const dir = '.local/open-data';
mkdirSync(dir, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.SPECTRUM_CHROME || undefined });
try {
  const page = await browser.newPage({ acceptDownloads: true });
  await page.goto('https://cdr.ffiec.gov/public/PWS/DownloadBulkData.aspx', { waitUntil: 'domcontentloaded' });
  await page.locator('#ListBox1').selectOption('ReportingSeriesSubsetSchedulesFourPeriods');
  await page.locator('#DatesDropDownList option').first().waitFor({ state: 'attached' });
  await page.locator('#TSVRadioButton').check();
  await page.waitForLoadState('networkidle');
  for (let year = 2026; year >= 2001; --year) {
    const path = dir + '/ffiec-' + year + '.zip';
    if (existsSync(path)) continue;
    await page.locator('#DatesDropDownList').selectOption({ label: String(year) });
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 90000 }), page.locator('#Download_0').click(),
    ]);
    if (!download.suggestedFilename().endsWith(year + '.zip')) throw Error('Unexpected CDR download');
    await download.saveAs(path);
    console.log(download.suggestedFilename());
    await new Promise(resolve => setTimeout(resolve, 1500));
  }
} finally {
  await browser.close();
}
