const base = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';
export async function get(path, options = {}){const res=await fetch(`${base}${path}`,options);if(!res.ok)throw new Error(`${res.status} ${res.statusText}`);return res.json()}
export async function post(path, options = {}){const res=await fetch(`${base}${path}`,{...options,method:'POST'});if(!res.ok)throw new Error(`${res.status} ${res.statusText}`);return res.json()}
