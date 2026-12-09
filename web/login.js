"use strict";
const form = document.querySelector("#loginForm");
const message = document.querySelector("#loginMessage");
const button = document.querySelector("#btnLogin");
const password = document.querySelector("#password");
if (new URLSearchParams(location.search).has("expired")) message.textContent = "登录已失效，请重新登录。";
document.querySelector("#showPassword").addEventListener("change", e => {
  password.type = e.target.checked ? "text" : "password";
});
form.addEventListener("submit", async e => {
  e.preventDefault();
  if (button.disabled) return;
  button.disabled = true;
  button.textContent = "正在登录…";
  message.textContent = "";
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({username: document.querySelector("#username").value.trim(), password: password.value}),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "请检查账号和密码格式");
    password.value = "";
    location.replace("/");
  } catch (error) {
    message.textContent = error instanceof TypeError ? "连接失败，请检查网络后重试。" : error.message;
    password.focus();
    button.disabled = false;
    button.textContent = "登录工作台 →";
  }
});
fetch("/api/auth/me").then(r => r.ok ? r.json() : null).then(info => {
  if (info) location.replace("/");
}).catch(() => {});
