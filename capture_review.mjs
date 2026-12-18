import assert from 'node:assert/strict';
import { dirname, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium } from 'playwright';

const [input, output] = process.argv.slice(2);
if (!input || !output) throw new Error('Provide review.html and a PNG path');
const base = pathToFileURL(dirname(resolve(input)) + sep).href;
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_EXECUTABLE || undefined,
  args: ['--disable-gpu','--disable-background-networking','--renderer-process-limit=2'],
});
try {
  const page = await browser.newPage({viewport:{width:1344,height:805},deviceScaleFactor:2,serviceWorkers:'block'});
  const blocked = [];
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => {
    if (route.request().url().startsWith(base)) return route.continue();
    blocked.push(route.request().url());
    return route.abort();
  });
  const review = pathToFileURL(resolve(input)).href;
  await page.goto(review,{waitUntil:'networkidle'});
  await page.getByRole('heading',{name:'Invoice close controls',exact:true}).waitFor();
  const dimensions = await page.evaluate(async () => {
    await Promise.all(Array.from(document.images,element=>element.decode()));
    return {
      images:document.images.length,scrollWidth:document.documentElement.scrollWidth,
      width:window.innerWidth,contentBottom:document.querySelector('main').getBoundingClientRect().bottom,
    };
  });
  assert.equal(dimensions.images,6);
  assert.ok(dimensions.scrollWidth<=dimensions.width);
  await page.screenshot({path:output,fullPage:true,animations:'disabled'});
  await page.setViewportSize({width:390,height:915});
  const narrow = await page.evaluate(()=>document.documentElement.scrollWidth);
  assert.equal(narrow,390);
  assert.deepEqual(blocked,[]);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({dimensions,narrow,externalRequests:0,pageErrors:0}));
} finally {
  await browser.close();
}
