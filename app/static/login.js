document.getElementById('f').onsubmit = async e => {
  e.preventDefault();
  const r = await fetch('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({password: document.getElementById('p').value})});
  if (r.ok) location = '/'; else document.getElementById('e').textContent = (await r.json()).error;
};
