import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { RectAreaLightUniformsLib } from "three/addons/lights/RectAreaLightUniformsLib.js";

// Blender light power -> three intensity (untuned approximation, see setLights).
const LIGHT_SCALE = 0.2;
const PI = Math.PI;

const TINT = new THREE.Color(0x3a7bff);

function disposeTree(root) {
  root.traverse((o) => {
    if (o.geometry) o.geometry.dispose();
    const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
    for (const m of mats) {
      for (const v of Object.values(m)) if (v && v.isTexture) v.dispose();
      m.dispose();
    }
  });
}

// Creates the viewer. onPick(names | null) is called on a click (not a drag) with the glTF node
// names from the clicked mesh up to the root (null when nothing was hit).
export function createViewer(canvas, onPick) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.setPixelRatio(window.devicePixelRatio);
  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.background = new THREE.Color(0x303030);

  const camera = new THREE.PerspectiveCamera(45, 1, 0.01, 1000);
  camera.position.set(0, 0.5, 3);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;

  RectAreaLightUniformsLib.init();
  const lightGroup = new THREE.Group();
  scene.add(lightGroup);

  const loader = new GLTFLoader();
  let model = null;
  let outline = null;
  let selected = new Set();
  let loadedOnce = false;
  let loadToken = 0;
  let currentLights = [];
  let lightsKey = null;

  function resize() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (w === 0 || h === 0) return;
    if (canvas.width !== Math.floor(w * renderer.getPixelRatio()) || canvas.height !== Math.floor(h * renderer.getPixelRatio())) {
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    }
  }

  function frame(box) {
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const r = Math.max(size.x, size.y, size.z, 0.01);
    controls.target.copy(center);
    camera.position.set(center.x, center.y + r * 0.3, center.z + r * 1.8);
    camera.near = r / 100;
    camera.far = r * 100;
    camera.updateProjectionMatrix();
    controls.update();
  }

  function applySelection() {
    if (outline) {
      scene.remove(outline);
      outline.dispose();
      outline = null;
    }
    if (!model) return;
    const box = new THREE.Box3();
    model.traverse((o) => {
      if (!o.isMesh) return;
      const hit = isSelected(o);
      for (const m of Array.isArray(o.material) ? o.material : [o.material]) {
        if (!m.emissive) continue;
        if (m.userData.baseEmissive === undefined) {
          m.userData.baseEmissive = m.emissive.clone();
          m.userData.baseEmissiveIntensity = m.emissiveIntensity;
        }
        m.emissive.copy(hit ? TINT : m.userData.baseEmissive);
        m.emissiveIntensity = hit ? 0.35 : m.userData.baseEmissiveIntensity;
      }
      if (hit) box.union(new THREE.Box3().setFromObject(o));
    });
    if (!box.isEmpty()) {
      outline = new THREE.Box3Helper(box, 0xf0b429);
      scene.add(outline);
    }
  }

  function isSelected(mesh) {
    for (let o = mesh; o; o = o.parent) {
      if (selected.has(o.name)) return true;
    }
    return false;
  }

  async function loadGlb(arrayBuffer) {
    const token = ++loadToken;
    const gltf = await loader.parseAsync(arrayBuffer, "");
    if (token !== loadToken) {
      disposeTree(gltf.scene);
      return;
    }
    if (model) {
      scene.remove(model);
      disposeTree(model);
    }
    model = gltf.scene;
    model.traverse((o) => {
      if (!o.isMesh) return;
      // Own materials per mesh so the selection tint never leaks onto other parts.
      o.material = Array.isArray(o.material) ? o.material.map((m) => m.clone()) : o.material.clone();
    });
    scene.add(model);
    if (!loadedOnce) {
      loadedOnce = true;
      const box = new THREE.Box3().setFromObject(model);
      if (!box.isEmpty()) frame(box);
    }
    applySelection();
    rebuildLights();
  }

  // names are Blender object names; GLTFLoader sanitizes node names, so match the same way.
  function setSelection(objectNames) {
    selected = new Set(objectNames.map((n) => THREE.PropertyBinding.sanitizeNodeName(n)));
    applySelection();
  }

  function setBackground(rgb) {
    scene.background = new THREE.Color().setRGB(rgb[0], rgb[1], rgb[2]);
  }

  // Environment (world) light: Sallie_World strength scales the room environment; null = default 1.
  function setWorldStrength(strength) {
    scene.environmentIntensity = strength === null ? 1 : Math.min(strength * 2, 1);
  }

  // Rebuilds all lights from state.lights (the GLB has none). Positions/directions are already glTF Y-up.
  // Approximation: irradiance at the scene centre E = W (SUN, W/m2) or W / (pi d^2) (others, matching
  // lighting.py's /0.3 factor); three intensity = E * LIGHT_SCALE, converted per light type
  // (candela = E d^2, rect-area nits = E d^2 / area). Not photometrically exact.
  function setLights(lights) {
    currentLights = lights;
    rebuildLights();
  }

  function rebuildLights() {
    const lights = currentLights;
    const center = model ? new THREE.Box3().setFromObject(model).getCenter(new THREE.Vector3()) : new THREE.Vector3();
    const key = JSON.stringify([lights, center.toArray()]);
    if (key === lightsKey) return; // avoid shader recompiles on unrelated state pushes
    lightsKey = key;
    for (const o of [...lightGroup.children]) {
      lightGroup.remove(o);
      if (o.dispose) o.dispose();
    }
    for (const l of lights) {
      const color = new THREE.Color().setRGB(l.color[0], l.color[1], l.color[2]);
      const pos = new THREE.Vector3(...l.position);
      const dir = new THREE.Vector3(...l.direction);
      const d = Math.max(pos.distanceTo(center), 0.05);
      const target = pos.clone().add(dir);
      let light;
      if (l.type === "SUN") {
        light = new THREE.DirectionalLight(color, l.energy * LIGHT_SCALE);
        light.target.position.copy(target);
        lightGroup.add(light.target);
      } else {
        const e = l.energy / (PI * d * d);
        if (l.type === "AREA") {
          const w = Math.max(l.size, 0.01);
          const h = Math.max(l.shape === "SQUARE" || l.shape === "DISK" ? l.size : l.size_y, 0.01);
          light = new THREE.RectAreaLight(color, (e * d * d * LIGHT_SCALE) / (w * h), w, h);
          light.lookAt(target);
        } else if (l.type === "SPOT") {
          light = new THREE.SpotLight(color, e * d * d * LIGHT_SCALE, 0, l.spot_size / 2, l.spot_blend, 2);
          light.target.position.copy(target);
          lightGroup.add(light.target);
        } else {
          light = new THREE.PointLight(color, e * d * d * LIGHT_SCALE, 0, 2);
        }
      }
      light.position.copy(pos);
      light.name = l.name;
      lightGroup.add(light);
    }
  }

  function cameraQuaternion() {
    const q = camera.quaternion;
    return [q.x, q.y, q.z, q.w];
  }

  let down = null;
  canvas.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; });
  canvas.addEventListener("pointerup", (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
    down = null;
    if (!model) return;
    const r = canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, camera);
    const hit = ray.intersectObject(model, true).find((h) => h.object.isMesh);
    if (!hit) return onPick(null);
    const names = [];
    for (let o = hit.object; o; o = o.parent) if (o.name) names.push(o.name);
    onPick(names);
  });

  renderer.setAnimationLoop(() => {
    resize();
    controls.update();
    renderer.render(scene, camera);
  });

  return { loadGlb, setSelection, setBackground, setLights, setWorldStrength, cameraQuaternion, hasModel: () => model !== null };
}
