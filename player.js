const apps = JSON.parse(document.getElementById("apps").textContent);
const query = [...new URL(location.href).searchParams];
const id = query.length === 1 && query[0][0] === "app" ? query[0][1] : null;
const app = id !== null && Object.hasOwn(apps, id) ? apps[id] : null;
const message = document.getElementById("message");

if (!app) {
  message.textContent = "This app is not available. ";
  const gallery = document.createElement("a");
  gallery.href = "../";
  gallery.textContent = "Browse the gallery";
  message.append(gallery);
} else {
  document.title = `${app.title} — Pyxel User Examples`;
  const script = document.createElement("script");
  script.src = `/pyxel/${app.runtime}/pyxel.js`;
  script.onerror = () => {
    message.textContent = "Could not load Pyxel. Reload the page to try again.";
  };
  script.onload = () => {
    const player = document.createElement("pyxel-play");
    player.setAttribute("root", "../apps");
    player.setAttribute("name", `${id}.pyxapp`);
    if (app.controls === "gamepad") player.setAttribute("gamepad", "enabled");
    if (app.packages.length) {
      player.setAttribute("packages", app.packages.join(","));
    }
    message.remove();
    document.body.append(player);
  };
  document.head.append(script);
}
