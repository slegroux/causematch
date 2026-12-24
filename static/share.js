// "Share" on a nonprofit's hours and on an attended shift (app/routes/hours.py
// ShareHours): the phone's share sheet, or, where the browser has none, a copy of the same
// text. The app itself sends and publishes nothing. Without this script the button stays
// hidden.
(function () {
  var canShare = typeof navigator.share === "function";
  var canCopy = !!(navigator.clipboard && navigator.clipboard.writeText);
  if (!canShare && !canCopy) return;

  document.querySelectorAll("[data-share]").forEach(function (button) {
    if (!canShare) button.textContent = "Copy to share";
    button.hidden = false;
    button.addEventListener("click", function () {
      var text = button.getAttribute("data-share");
      if (canShare) {
        navigator.share({ text: text }).catch(function () {}); // closed without sharing
        return;
      }
      navigator.clipboard.writeText(text).then(
        function () {
          button.textContent = "Copied";
        },
        function () {
          button.textContent = "Couldn't copy";
        }
      );
    });
  });
})();
