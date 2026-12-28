const amount = document.querySelector("#amount");
const charge = document.querySelector("#charge");
const verdict = document.querySelector("#verdict");
const currency = new Intl.NumberFormat("en-IN", {style:"currency", currency:"INR", maximumFractionDigits:0});
amount.disabled = false;
amount.addEventListener("input", () => {
  const value = amount.valueAsNumber;
  const difference = value - 3000;
  charge.value = currency.format(value);
  document.querySelector("#receipt-total").textContent = charge.value;
  verdict.classList.toggle("over", difference > 0);
  verdict.textContent = difference > 0 ? `Above cap · ${currency.format(difference)} over the limit`
    : difference < 0 ? `Within cap · ${currency.format(-difference)} below the limit` : "Within cap · exactly at the limit";
});

