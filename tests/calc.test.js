// Run with: node tests/calc.test.js
const assert = require('assert');
const { breakEvenKwh, monthlyCost, cheapest } = require('../js/calc.js');

// $60/month plan at $0.30/kWh vs paying $0.45/kWh: break-even at 60 / 0.15 = 400 kWh
assert.ok(Math.abs(breakEvenKwh(60, 0.45, 0.30) - 400) < 1e-6);
// No gap means the subscription never pays off
assert.strictEqual(breakEvenKwh(60, 0.30, 0.30), null);
assert.strictEqual(monthlyCost(400, 60, 0.30), 180);

const opts = [
  { id: 'a', monthly_fee: 60, price_per_kwh: 0.30 },
  { id: 'b', monthly_fee: 0, price_per_kwh: 0.45 },
];
assert.strictEqual(cheapest(opts, 200).id, 'b'); // 90 vs 60+60=120
assert.strictEqual(cheapest(opts, 600).id, 'a'); // 450 vs 240
console.log('calc tests passed');
