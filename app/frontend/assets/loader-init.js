// Run before the loader markup is painted, without an inline script.
try {
  if (sessionStorage.getItem("gramsevak_loader_seen")) {
    document.getElementById("globalLoader").style.display = "none";
  }
} catch {
  // The normal initialization dismisses the loader if storage is unavailable.
}
