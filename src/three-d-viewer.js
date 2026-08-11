import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

function disposeObject(root) {
  root?.traverse?.((object) => {
    object.geometry?.dispose?.();
    const materials = Array.isArray(object.material) ? object.material : [object.material];
    materials.filter(Boolean).forEach((material) => {
      Object.values(material).forEach((value) => value?.isTexture && value.dispose?.());
      material.dispose?.();
    });
  });
}

export class ThreeDViewer {
  constructor(container) {
    this.container = container;
    this.model = null;
    this.loadToken = 0;
    this.visible = false;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0xf3f5f8);
    this.camera = new THREE.PerspectiveCamera(38, 1, 0.01, 1000);
    this.camera.position.set(2.8, 2.0, 3.6);

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.domElement.className = "three-d-canvas";
    this.renderer.domElement.setAttribute("aria-label", "3D 模型交互预览");
    this.renderer.domElement.hidden = true;
    this.container.append(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.minDistance = 0.2;
    this.controls.maxDistance = 40;

    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x667085, 2.4));
    const keyLight = new THREE.DirectionalLight(0xffffff, 3.2);
    keyLight.position.set(4, 6, 5);
    this.scene.add(keyLight);
    const rimLight = new THREE.DirectionalLight(0xb8d8ff, 1.8);
    rimLight.position.set(-5, 2, -4);
    this.scene.add(rimLight);

    this.ground = new THREE.GridHelper(8, 24, 0xc3cad5, 0xdfe4eb);
    this.ground.material.transparent = true;
    this.ground.material.opacity = 0.45;
    this.scene.add(this.ground);

    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.container);
    this.resize();
    this.animate();
  }

  resize() {
    const width = Math.max(1, this.container.clientWidth);
    const height = Math.max(1, this.container.clientHeight);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(width, height, false);
  }

  animate() {
    this.animationFrame = requestAnimationFrame(() => this.animate());
    if (!this.visible) return;
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }

  clear() {
    this.loadToken += 1;
    if (this.model) {
      this.scene.remove(this.model);
      disposeObject(this.model);
      this.model = null;
    }
    this.visible = false;
    this.renderer.domElement.hidden = true;
  }

  async load(url) {
    const loadToken = this.loadToken + 1;
    this.loadToken = loadToken;
    if (this.model) {
      this.scene.remove(this.model);
      disposeObject(this.model);
      this.model = null;
    }
    const loader = new GLTFLoader();
    const gltf = await new Promise((resolve, reject) => loader.load(url, resolve, undefined, reject));
    if (loadToken !== this.loadToken) {
      disposeObject(gltf.scene);
      return false;
    }

    this.model = gltf.scene;
    this.scene.add(this.model);
    const box = new THREE.Box3().setFromObject(this.model);
    if (box.isEmpty()) {
      this.scene.remove(this.model);
      disposeObject(this.model);
      this.model = null;
      this.visible = false;
      this.renderer.domElement.hidden = true;
      throw new Error("模型文件没有可显示的网格");
    }
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    this.model.position.sub(center);
    this.model.position.y += size.y * 0.5;

    const radius = Math.max(size.x, size.y, size.z, 0.1);
    const distance = radius / Math.tan(THREE.MathUtils.degToRad(this.camera.fov * 0.5));
    this.camera.position.set(distance * 0.75, distance * 0.52, distance * 0.95);
    this.camera.near = Math.max(0.001, distance / 1000);
    this.camera.far = Math.max(100, distance * 20);
    this.camera.updateProjectionMatrix();
    this.controls.target.set(0, size.y * 0.45, 0);
    this.controls.minDistance = Math.max(0.05, radius * 0.25);
    this.controls.maxDistance = Math.max(10, radius * 8);
    this.controls.update();
    this.ground.position.y = 0;
    this.visible = true;
    this.renderer.domElement.hidden = false;
    this.resize();
    return true;
  }

  destroy() {
    this.clear();
    cancelAnimationFrame(this.animationFrame);
    this.resizeObserver.disconnect();
    this.controls.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}
