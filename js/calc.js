// Cost helpers for the charging dashboard. Pure functions, no DOM.

// Monthly kWh at which a subscription costs the same as paying per kWh without it.
// Returns null when the subscription never pays off (rate gap is zero or negative).
function breakEvenKwh(monthlyFee, rateWithout, rateWith) {
  const gap = rateWithout - rateWith;
  if (gap <= 0) return null;
  return monthlyFee / gap;
}

// Total monthly cost for a given kWh volume: fee plus energy.
function monthlyCost(kwh, monthlyFee, pricePerKwh) {
  return monthlyFee + kwh * pricePerKwh;
}

// Pick the option with the lowest total cost for a volume.
function cheapest(options, kwh) {
  return options
    .map(o => ({ id: o.id, cost: monthlyCost(kwh, o.monthly_fee, o.price_per_kwh) }))
    .sort((a, b) => a.cost - b.cost)[0];
}

if (typeof module !== 'undefined') {
  module.exports = { breakEvenKwh, monthlyCost, cheapest };
}
