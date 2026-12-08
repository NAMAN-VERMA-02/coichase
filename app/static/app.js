// Upload page: send the file as soon as one is picked.
var file = document.getElementById("file");
if (file) {
  file.addEventListener("change", function () {
    if (!file.files.length) return;
    document.getElementById("busy").hidden = false;
    document.querySelector(".picker").textContent = "Uploading…";
    document.getElementById("upload").submit();
  });
}

// Vendor page: copy the upload link.
var copy = document.getElementById("copy");
if (copy) {
  copy.addEventListener("click", function () {
    navigator.clipboard.writeText(document.getElementById("link").value);
    copy.textContent = "Copied";
  });
}

// Compliance report: the browser's print dialog also saves as PDF.
var print = document.getElementById("print");
if (print) {
  print.addEventListener("click", function () { window.print(); });
}
