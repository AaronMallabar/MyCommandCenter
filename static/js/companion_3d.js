(function () {
    "use strict";

    const THREE_CDN = "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.min.js";
    let threePromise = null;

    function loadThree() {
        if (!threePromise) {
            threePromise = import(THREE_CDN).catch((err) => {
                threePromise = null;
                throw err;
            });
        }
        return threePromise;
    }

    function disposeObject3D(obj) {
        if (!obj) return;
        obj.traverse((child) => {
            if (child.geometry && typeof child.geometry.dispose === "function") {
                child.geometry.dispose();
            }
            if (child.material) {
                const mats = Array.isArray(child.material) ? child.material : [child.material];
                for (const m of mats) {
                    if (m && typeof m.dispose === "function") m.dispose();
                }
            }
        });
    }

    class Companion3DController {
        constructor(canvas) {
            this.canvas = canvas;
            this.THREE = null;
            this.renderer = null;
            this.scene = null;
            this.camera = null;
            this.supported = false;
            this.ready = false;
            this.paused = false;
            this.rafId = null;
            this.lastTime = 0;

            this.state = {
                animal: "penguin",
                mood: "happy",
                personality: "coach",
            };

            this.motion = {
                walking: false,
                dir: 1,
                speedRatio: 0,
                airborne: false,
                dragging: false,
                lookX: 0,
                lookY: 0,
            };

            this.trick = null;
            this.walkPhase = 0;
            this.idleTime = 0;
            this.blinkTimer = 2.8;
            this.blinkProgress = 0;
            this.currentYaw = 0;
            this.currentLookX = 0;
            this.currentLookY = 0;

            this.characterRoot = null;
            this.pelvisGroup = null;
            this.headPivot = null;
            this.leftArmPivot = null;
            this.rightArmPivot = null;
            this.leftLegPivot = null;
            this.rightLegPivot = null;
            this.tailPivot = null;
            this.faceGroup = null;
            this.eyeLeftGroup = null;
            this.eyeRightGroup = null;
            this.propGroup = null;
            this.propOrbitGroup = null;
            this.shadowMesh = null;
            this.particles = [];
            this.particleGroup = null;
        }

        async init() {
            if (!this.canvas) return false;
            try {
                const THREE = await loadThree();
                this.THREE = THREE;

                const renderer = new THREE.WebGLRenderer({
                    canvas: this.canvas,
                    alpha: true,
                    antialias: true,
                    powerPreference: "high-performance",
                });
                renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
                renderer.setSize(112, 112, false);
                renderer.outputColorSpace = THREE.SRGBColorSpace;
                renderer.toneMapping = THREE.ACESFilmicToneMapping;
                renderer.toneMappingExposure = 1.08;
                this.renderer = renderer;

                const scene = new THREE.Scene();
                this.scene = scene;

                const camera = new THREE.PerspectiveCamera(34, 1, 0.1, 50);
                camera.position.set(0, 1.36, 5.85);
                camera.lookAt(0, 1.02, 0);
                this.camera = camera;

                // Studio lighting
                scene.add(new THREE.AmbientLight(0xffffff, 0.72));

                const hemi = new THREE.HemisphereLight(0xe0f2fe, 0x0f172a, 0.7);
                hemi.position.set(0, 5, 0);
                scene.add(hemi);

                const keyLight = new THREE.DirectionalLight(0xfffbeb, 1.35);
                keyLight.position.set(3.2, 5.0, 4.2);
                scene.add(keyLight);

                const rimLight = new THREE.DirectionalLight(0x38bdf8, 0.95);
                rimLight.position.set(-3.2, 2.6, -2.5);
                scene.add(rimLight);

                // Ground contact shadow
                const shadowGeo = new THREE.CircleGeometry(0.68, 28);
                shadowGeo.rotateX(-Math.PI / 2);
                const shadowMat = new THREE.MeshBasicMaterial({
                    color: 0x020617,
                    transparent: true,
                    opacity: 0.34,
                    depthWrite: false,
                });
                this.shadowMesh = new THREE.Mesh(shadowGeo, shadowMat);
                this.shadowMesh.position.set(0, 0.02, 0);
                scene.add(this.shadowMesh);

                this.particleGroup = new THREE.Group();
                scene.add(this.particleGroup);

                this.supported = true;
                this.ready = true;
                this._rebuildCharacter();
                this._startLoop();

                document.addEventListener("visibilitychange", () => {
                    if (!document.hidden && !this.paused && this.supported) {
                        this.lastTime = performance.now();
                        this._startLoop();
                    }
                });
                return true;
            } catch (err) {
                this.supported = false;
                this.ready = false;
                return false;
            }
        }

        setPaused(paused) {
            this.paused = !!paused;
            if (!this.paused && this.supported && !this.rafId) {
                this.lastTime = performance.now();
                this._startLoop();
            }
        }

        updateState(nextState) {
            if (!nextState) return;
            const animal = nextState.animal || this.state.animal;
            const mood = nextState.mood || this.state.mood;
            const personality = nextState.personality || this.state.personality;

            const animalChanged = animal !== this.state.animal;
            const moodChanged = mood !== this.state.mood;
            const persChanged = personality !== this.state.personality;

            this.state = { animal, mood, personality };
            if (!this.ready) return;

            if (animalChanged) {
                this._rebuildCharacter();
            } else {
                if (moodChanged) {
                    this._rebuildFace();
                    this._applyBodyMoodScale();
                }
                if (persChanged) {
                    this._rebuildProps();
                }
            }
        }

        setMotion(motion) {
            Object.assign(this.motion, motion || {});
        }

        playTrick(name) {
            if (!this.ready) return;
            const durations = {
                backflip: 1.05,
                spin: 0.95,
                jumping_jacks: 1.35,
                scan: 1.25,
                zen_float: 1.5,
                pet: 0.85,
            };
            const trickName = durations[name] ? name : "backflip";
            this.trick = {
                name: trickName,
                elapsed: 0,
                duration: durations[trickName],
            };
            const colorMap = {
                backflip: 0x4ade80,
                spin: 0x38bdf8,
                jumping_jacks: 0xf59e0b,
                scan: 0x22d3ee,
                zen_float: 0x34d399,
                pet: 0xfb7185,
            };
            this._spawnParticleBurst(colorMap[trickName] || 0xfacc15, 7);
        }

        _mat(color, opts = {}) {
            return new this.THREE.MeshStandardMaterial({
                color,
                roughness: opts.roughness ?? 0.42,
                metalness: opts.metalness ?? 0.06,
                emissive: opts.emissive ?? 0x000000,
                emissiveIntensity: opts.emissiveIntensity ?? 0,
                transparent: opts.transparent ?? false,
                opacity: opts.opacity ?? 1,
            });
        }

        _rebuildCharacter() {
            const THREE = this.THREE;
            if (!THREE || !this.scene) return;

            if (this.characterRoot) {
                this.scene.remove(this.characterRoot);
                disposeObject3D(this.characterRoot);
            }

            this.characterRoot = new THREE.Group();
            this.pelvisGroup = new THREE.Group();
            this.characterRoot.add(this.pelvisGroup);

            this.headPivot = new THREE.Group();
            this.leftArmPivot = new THREE.Group();
            this.rightArmPivot = new THREE.Group();
            this.leftLegPivot = new THREE.Group();
            this.rightLegPivot = new THREE.Group();
            this.tailPivot = new THREE.Group();
            this.faceGroup = new THREE.Group();
            this.propGroup = new THREE.Group();
            this.propOrbitGroup = new THREE.Group();

            this.pelvisGroup.add(
                this.headPivot,
                this.leftArmPivot,
                this.rightArmPivot,
                this.leftLegPivot,
                this.rightLegPivot,
                this.tailPivot
            );
            this.headPivot.add(this.faceGroup, this.propGroup);
            this.pelvisGroup.add(this.propOrbitGroup);

            const animal = this.state.animal;
            this._buildAnimalGeometry(animal);
            this._applyBodyMoodScale();
            this._rebuildFace();
            this._rebuildProps();

            this.scene.add(this.characterRoot);
        }

        _buildAnimalGeometry(animal) {
            const THREE = this.THREE;
            const pelvis = this.pelvisGroup;

            const addMesh = (parent, geo, mat, pos = [0, 0, 0], rot = [0, 0, 0], scale = [1, 1, 1]) => {
                const m = new THREE.Mesh(geo, mat);
                m.position.set(pos[0], pos[1], pos[2]);
                m.rotation.set(rot[0], rot[1], rot[2]);
                m.scale.set(scale[0], scale[1], scale[2]);
                parent.add(m);
                return m;
            };

            if (animal === "penguin") {
                const navy = this._mat(0x1e293b, { roughness: 0.38 });
                const white = this._mat(0xf8fafc, { roughness: 0.48 });
                const orange = this._mat(0xf59e0b, { roughness: 0.35 });

                addMesh(pelvis, new THREE.SphereGeometry(0.56, 28, 24), navy, [0, 0.72, 0], [0, 0, 0], [1.0, 1.06, 0.92]);
                addMesh(pelvis, new THREE.SphereGeometry(0.45, 24, 20), white, [0, 0.69, 0.17], [0, 0, 0], [0.95, 1.0, 0.78]);

                this.headPivot.position.set(0, 1.32, 0.02);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.47, 28, 24), navy, [0, 0.1, 0], [0, 0, 0], [1.04, 0.96, 0.98]);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.36, 22, 18), white, [0, 0.04, 0.18], [0, 0, 0], [0.96, 0.88, 0.76]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.11, 0.24, 16), orange, [0, 0.01, 0.52], [Math.PI / 2, 0, 0]);

                this.leftArmPivot.position.set(-0.52, 0.96, 0.02);
                addMesh(this.leftArmPivot, new THREE.CapsuleGeometry(0.11, 0.34, 8, 12), navy, [-0.08, -0.2, 0], [0, 0, 0.32], [0.72, 1, 1.15]);

                this.rightArmPivot.position.set(0.52, 0.96, 0.02);
                addMesh(this.rightArmPivot, new THREE.CapsuleGeometry(0.11, 0.34, 8, 12), navy, [0.08, -0.2, 0], [0, 0, -0.32], [0.72, 1, 1.15]);

                this.leftLegPivot.position.set(-0.24, 0.2, 0.04);
                addMesh(this.leftLegPivot, new THREE.SphereGeometry(0.16, 16, 12), orange, [0, -0.1, 0.08], [0, 0, 0], [1.0, 0.45, 1.38]);

                this.rightLegPivot.position.set(0.24, 0.2, 0.04);
                addMesh(this.rightLegPivot, new THREE.SphereGeometry(0.16, 16, 12), orange, [0, -0.1, 0.08], [0, 0, 0], [1.0, 0.45, 1.38]);

                this.tailPivot.position.set(0, 0.34, -0.45);
                addMesh(this.tailPivot, new THREE.ConeGeometry(0.14, 0.26, 12), navy, [0, 0, -0.08], [-Math.PI / 2.2, 0, 0]);

                this.faceZ = 0.44;
                this.faceY = 0.08;
                this.hatY = 0.52;
                return;
            }

            if (animal === "fox" || animal === "shiba") {
                const isFox = animal === "fox";
                const fur = this._mat(isFox ? 0xf97316 : 0xf59e0b, { roughness: 0.46 });
                const darkFur = this._mat(isFox ? 0xc2410c : 0xb45309, { roughness: 0.46 });
                const cream = this._mat(isFox ? 0xfff7ed : 0xfef3c7, { roughness: 0.5 });
                const innerEar = this._mat(isFox ? 0xfed7aa : 0xfde68a, { roughness: 0.5 });
                const noseMat = this._mat(0x0f172a, { roughness: 0.25 });

                addMesh(pelvis, new THREE.CapsuleGeometry(0.36, 0.36, 12, 20), fur, [0, 0.65, 0], [0, 0, 0], [1.06, 1.0, 0.94]);
                addMesh(pelvis, new THREE.SphereGeometry(0.3, 18, 16), cream, [0, 0.63, 0.16], [0, 0, 0], [0.9, 1.05, 0.72]);

                this.headPivot.position.set(0, 1.24, 0.04);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.46, 26, 22), fur, [0, 0.1, 0], [0, 0, 0], [1.08, 0.95, 0.96]);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.35, 20, 18), cream, [0, -0.02, 0.19], [0, 0, 0], [1.06, 0.74, 0.78]);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.16, 16, 14), cream, [0, -0.01, 0.44], [0, 0, 0], [1.05, 0.75, 1.05]);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.075, 14, 12), noseMat, [0, 0.04, 0.58]);

                // Pointy ears
                addMesh(this.headPivot, new THREE.ConeGeometry(0.17, 0.36, 14), darkFur, [-0.28, 0.5, -0.02], [0.08, 0, 0.28]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.1, 0.24, 12), innerEar, [-0.27, 0.48, 0.05], [0.08, 0, 0.28]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.17, 0.36, 14), darkFur, [0.28, 0.5, -0.02], [0.08, 0, -0.28]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.1, 0.24, 12), innerEar, [0.27, 0.48, 0.05], [0.08, 0, -0.28]);

                if (!isFox) {
                    // Shiba eyebrows
                    addMesh(this.headPivot, new THREE.SphereGeometry(0.055, 10, 10), cream, [-0.16, 0.26, 0.41], [0, 0, 0], [1.2, 0.8, 0.6]);
                    addMesh(this.headPivot, new THREE.SphereGeometry(0.055, 10, 10), cream, [0.16, 0.26, 0.41], [0, 0, 0], [1.2, 0.8, 0.6]);
                }

                this.leftArmPivot.position.set(-0.39, 0.86, 0.04);
                addMesh(this.leftArmPivot, new THREE.CapsuleGeometry(0.1, 0.28, 8, 12), fur, [-0.04, -0.18, 0], [0, 0, 0.22]);

                this.rightArmPivot.position.set(0.39, 0.86, 0.04);
                addMesh(this.rightArmPivot, new THREE.CapsuleGeometry(0.1, 0.28, 8, 12), fur, [0.04, -0.18, 0], [0, 0, -0.22]);

                this.leftLegPivot.position.set(-0.2, 0.24, 0.04);
                addMesh(this.leftLegPivot, new THREE.CapsuleGeometry(0.11, 0.16, 8, 12), darkFur, [0, -0.1, 0.03]);

                this.rightLegPivot.position.set(0.2, 0.24, 0.04);
                addMesh(this.rightLegPivot, new THREE.CapsuleGeometry(0.11, 0.16, 8, 12), darkFur, [0, -0.1, 0.03]);

                // Bushy tail
                this.tailPivot.position.set(0, 0.42, -0.35);
                if (isFox) {
                    addMesh(this.tailPivot, new THREE.CapsuleGeometry(0.16, 0.34, 10, 14), fur, [0, 0.16, -0.2], [-0.8, 0, 0]);
                    addMesh(this.tailPivot, new THREE.SphereGeometry(0.16, 14, 12), cream, [0, 0.33, -0.36]);
                } else {
                    addMesh(this.tailPivot, new THREE.TorusGeometry(0.18, 0.1, 12, 20, Math.PI * 1.35), fur, [0, 0.22, -0.14], [0, Math.PI / 2, 0.3]);
                }

                this.faceZ = 0.45;
                this.faceY = 0.12;
                this.hatY = 0.52;
                return;
            }

            if (animal === "cat") {
                const slate = this._mat(0x64748b, { roughness: 0.42 });
                const lightSlate = this._mat(0x94a3b8, { roughness: 0.42 });
                const belly = this._mat(0xe2e8f0, { roughness: 0.5 });
                const pink = this._mat(0xfda4af, { roughness: 0.4 });

                addMesh(pelvis, new THREE.CapsuleGeometry(0.35, 0.35, 12, 20), slate, [0, 0.64, 0], [0, 0, 0], [1.04, 1.0, 0.94]);
                addMesh(pelvis, new THREE.SphereGeometry(0.28, 18, 16), belly, [0, 0.62, 0.16], [0, 0, 0], [0.92, 1.05, 0.72]);

                this.headPivot.position.set(0, 1.24, 0.03);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.45, 26, 22), lightSlate, [0, 0.1, 0], [0, 0, 0], [1.06, 0.95, 0.95]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.16, 0.32, 14), slate, [-0.27, 0.49, 0], [0.06, 0, 0.26]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.095, 0.21, 12), pink, [-0.26, 0.47, 0.05], [0.06, 0, 0.26]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.16, 0.32, 14), slate, [0.27, 0.49, 0], [0.06, 0, -0.26]);
                addMesh(this.headPivot, new THREE.ConeGeometry(0.095, 0.21, 12), pink, [0.26, 0.47, 0.05], [0.06, 0, -0.26]);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.06, 12, 10), pink, [0, 0.04, 0.45], [0, 0, 0], [1.2, 0.85, 0.8]);

                // Whiskers
                const whiskerMat = this._mat(0x1e293b, { roughness: 0.3 });
                for (const side of [-1, 1]) {
                    addMesh(this.headPivot, new THREE.CylinderGeometry(0.01, 0.01, 0.24, 6), whiskerMat, [side * 0.34, 0.03, 0.38], [0, 0, Math.PI / 2 + side * 0.08]);
                    addMesh(this.headPivot, new THREE.CylinderGeometry(0.01, 0.01, 0.24, 6), whiskerMat, [side * 0.34, -0.04, 0.38], [0, 0, Math.PI / 2 - side * 0.08]);
                }

                this.leftArmPivot.position.set(-0.38, 0.86, 0.03);
                addMesh(this.leftArmPivot, new THREE.CapsuleGeometry(0.1, 0.28, 8, 12), slate, [-0.04, -0.18, 0], [0, 0, 0.2]);

                this.rightArmPivot.position.set(0.38, 0.86, 0.03);
                addMesh(this.rightArmPivot, new THREE.CapsuleGeometry(0.1, 0.28, 8, 12), slate, [0.04, -0.18, 0], [0, 0, -0.2]);

                this.leftLegPivot.position.set(-0.2, 0.24, 0.03);
                addMesh(this.leftLegPivot, new THREE.CapsuleGeometry(0.1, 0.16, 8, 12), slate, [0, -0.1, 0.03]);

                this.rightLegPivot.position.set(0.2, 0.24, 0.03);
                addMesh(this.rightLegPivot, new THREE.CapsuleGeometry(0.1, 0.16, 8, 12), slate, [0, -0.1, 0.03]);

                this.tailPivot.position.set(0, 0.38, -0.34);
                addMesh(this.tailPivot, new THREE.CapsuleGeometry(0.065, 0.5, 8, 12), slate, [0, 0.26, -0.16], [-0.55, 0, 0]);

                this.faceZ = 0.43;
                this.faceY = 0.1;
                this.hatY = 0.51;
                return;
            }

            if (animal === "frog") {
                const green = this._mat(0x22c55e, { roughness: 0.36 });
                const brightGreen = this._mat(0x4ade80, { roughness: 0.36 });
                const mint = this._mat(0xbbf7d0, { roughness: 0.45 });

                addMesh(pelvis, new THREE.SphereGeometry(0.5, 24, 20), green, [0, 0.62, 0], [0, 0, 0], [1.08, 0.94, 0.95]);
                addMesh(pelvis, new THREE.SphereGeometry(0.4, 20, 18), mint, [0, 0.6, 0.16], [0, 0, 0], [0.95, 0.88, 0.78]);

                this.headPivot.position.set(0, 1.18, 0.03);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.46, 26, 20), brightGreen, [0, 0.05, 0], [0, 0, 0], [1.14, 0.82, 0.96]);
                // Frog eye bumps
                addMesh(this.headPivot, new THREE.SphereGeometry(0.17, 18, 16), green, [-0.25, 0.36, 0.16]);
                addMesh(this.headPivot, new THREE.SphereGeometry(0.17, 18, 16), green, [0.25, 0.36, 0.16]);

                this.leftArmPivot.position.set(-0.46, 0.78, 0.04);
                addMesh(this.leftArmPivot, new THREE.CapsuleGeometry(0.095, 0.26, 8, 12), green, [-0.06, -0.16, 0.02], [0, 0, 0.28]);

                this.rightArmPivot.position.set(0.46, 0.78, 0.04);
                addMesh(this.rightArmPivot, new THREE.CapsuleGeometry(0.095, 0.26, 8, 12), green, [0.06, -0.16, 0.02], [0, 0, -0.28]);

                this.leftLegPivot.position.set(-0.26, 0.2, 0.04);
                addMesh(this.leftLegPivot, new THREE.SphereGeometry(0.16, 16, 12), green, [-0.03, -0.09, 0.07], [0, 0, 0], [1.1, 0.46, 1.35]);

                this.rightLegPivot.position.set(0.26, 0.2, 0.04);
                addMesh(this.rightLegPivot, new THREE.SphereGeometry(0.16, 16, 12), green, [0.03, -0.09, 0.07], [0, 0, 0], [1.1, 0.46, 1.35]);

                this.faceZ = 0.45;
                this.faceY = 0.12;
                this.hatY = 0.45;
                return;
            }

            // robot (new!)
            const shell = this._mat(0xe2e8f0, { roughness: 0.28, metalness: 0.35 });
            const steel = this._mat(0x475569, { roughness: 0.32, metalness: 0.55 });
            const visor = this._mat(0x0f172a, { roughness: 0.18, metalness: 0.4 });
            const cyanGlow = this._mat(0x38bdf8, { roughness: 0.2, emissive: 0x0ea5e9, emissiveIntensity: 0.85 });

            addMesh(pelvis, new THREE.BoxGeometry(0.76, 0.68, 0.56), shell, [0, 0.68, 0]);
            addMesh(pelvis, new THREE.BoxGeometry(0.44, 0.32, 0.06), steel, [0, 0.7, 0.28]);
            addMesh(pelvis, new THREE.SphereGeometry(0.09, 16, 14), cyanGlow, [0, 0.7, 0.31]);

            this.headPivot.position.set(0, 1.28, 0);
            addMesh(this.headPivot, new THREE.BoxGeometry(0.84, 0.62, 0.64), shell, [0, 0.12, 0]);
            addMesh(this.headPivot, new THREE.BoxGeometry(0.66, 0.38, 0.08), visor, [0, 0.12, 0.3]);
            // Antenna
            addMesh(this.headPivot, new THREE.CylinderGeometry(0.025, 0.03, 0.24, 10), steel, [0, 0.54, 0]);
            addMesh(this.headPivot, new THREE.SphereGeometry(0.075, 14, 12), cyanGlow, [0, 0.68, 0]);
            // Ear pods
            addMesh(this.headPivot, new THREE.CylinderGeometry(0.12, 0.12, 0.1, 14), steel, [-0.45, 0.12, 0], [0, 0, Math.PI / 2]);
            addMesh(this.headPivot, new THREE.CylinderGeometry(0.12, 0.12, 0.1, 14), steel, [0.45, 0.12, 0], [0, 0, Math.PI / 2]);

            this.leftArmPivot.position.set(-0.46, 0.88, 0);
            addMesh(this.leftArmPivot, new THREE.CapsuleGeometry(0.09, 0.28, 8, 12), steel, [-0.05, -0.18, 0], [0, 0, 0.2]);
            addMesh(this.leftArmPivot, new THREE.SphereGeometry(0.11, 14, 12), shell, [-0.08, -0.35, 0]);

            this.rightArmPivot.position.set(0.46, 0.88, 0);
            addMesh(this.rightArmPivot, new THREE.CapsuleGeometry(0.09, 0.28, 8, 12), steel, [0.05, -0.18, 0], [0, 0, -0.2]);
            addMesh(this.rightArmPivot, new THREE.SphereGeometry(0.11, 14, 12), shell, [0.08, -0.35, 0]);

            this.leftLegPivot.position.set(-0.21, 0.3, 0);
            addMesh(this.leftLegPivot, new THREE.CapsuleGeometry(0.1, 0.16, 8, 12), steel, [0, -0.1, 0]);
            addMesh(this.leftLegPivot, new THREE.BoxGeometry(0.22, 0.1, 0.3), shell, [0, -0.22, 0.05]);

            this.rightLegPivot.position.set(0.21, 0.3, 0);
            addMesh(this.rightLegPivot, new THREE.CapsuleGeometry(0.1, 0.16, 8, 12), steel, [0, -0.1, 0]);
            addMesh(this.rightLegPivot, new THREE.BoxGeometry(0.22, 0.1, 0.3), shell, [0, -0.22, 0.05]);

            this.faceZ = 0.35;
            this.faceY = 0.12;
            this.hatY = 0.45;
        }

        _applyBodyMoodScale() {
            if (!this.pelvisGroup) return;
            const isChonk = this.state.mood === "overeaten";
            this.pelvisGroup.scale.set(isChonk ? 1.12 : 1, isChonk ? 0.95 : 1, isChonk ? 1.12 : 1);
        }

        _rebuildFace() {
            const THREE = this.THREE;
            if (!THREE || !this.faceGroup) return;

            while (this.faceGroup.children.length > 0) {
                const c = this.faceGroup.children.pop();
                disposeObject3D(c);
            }

            const animal = this.state.animal;
            const mood = this.state.mood;
            const isFrog = animal === "frog";
            const isRobot = animal === "robot";

            const eyeColor = isRobot ? 0x38bdf8 : 0x0f172a;
            const eyeMat = isRobot
                ? this._mat(0x38bdf8, { emissive: 0x38bdf8, emissiveIntensity: 0.9 })
                : this._mat(eyeColor, { roughness: 0.18 });
            const whiteMat = this._mat(0xffffff, { roughness: 0.2, emissive: isRobot ? 0xe0f2fe : 0x000000, emissiveIntensity: isRobot ? 0.4 : 0 });
            const blushMat = this._mat(0xfb7185, { roughness: 0.5, transparent: true, opacity: 0.55 });
            const mouthMat = isRobot
                ? this._mat(0x38bdf8, { emissive: 0x38bdf8, emissiveIntensity: 0.7 })
                : this._mat(0x0f172a, { roughness: 0.3 });

            this.eyeLeftGroup = new THREE.Group();
            this.eyeRightGroup = new THREE.Group();

            const eyeX = isFrog ? 0.25 : 0.17;
            const eyeY = isFrog ? 0.36 : (this.faceY + 0.06);
            const eyeZ = isFrog ? 0.31 : this.faceZ;

            this.eyeLeftGroup.position.set(-eyeX, eyeY, eyeZ);
            this.eyeRightGroup.position.set(eyeX, eyeY, eyeZ);
            this.faceGroup.add(this.eyeLeftGroup, this.eyeRightGroup);

            const makeHappyArc = (grp) => {
                const arc = new THREE.Mesh(new THREE.TorusGeometry(0.055, 0.016, 8, 16, Math.PI), eyeMat);
                arc.position.y = -0.01;
                grp.add(arc);
            };
            const makeTiredArc = (grp) => {
                const arc = new THREE.Mesh(new THREE.TorusGeometry(0.055, 0.015, 8, 16, Math.PI), eyeMat);
                arc.rotation.z = Math.PI;
                arc.position.y = 0.02;
                grp.add(arc);
            };
            const makeRoundEye = (grp, radius = 0.058, wide = false) => {
                if (wide || isFrog) {
                    const scl = new THREE.Mesh(new THREE.SphereGeometry(radius * 1.45, 14, 12), whiteMat);
                    scl.scale.set(1, 1, 0.6);
                    grp.add(scl);
                    const pup = new THREE.Mesh(new THREE.SphereGeometry(radius * 0.75, 12, 10), eyeMat);
                    pup.position.z = 0.032;
                    grp.add(pup);
                } else {
                    const e = new THREE.Mesh(new THREE.SphereGeometry(radius, 14, 12), eyeMat);
                    e.scale.set(1, 1.05, 0.65);
                    grp.add(e);
                    if (!isRobot) {
                        const glint = new THREE.Mesh(new THREE.SphereGeometry(radius * 0.34, 8, 8), whiteMat);
                        glint.position.set(-radius * 0.28, radius * 0.3, radius * 0.56);
                        grp.add(glint);
                    }
                }
            };

            if (mood === "celebrating" || mood === "overeaten") {
                makeHappyArc(this.eyeLeftGroup);
                makeHappyArc(this.eyeRightGroup);
            } else if (mood === "tired") {
                makeTiredArc(this.eyeLeftGroup);
                makeTiredArc(this.eyeRightGroup);
            } else if (mood === "overwhelmed") {
                makeRoundEye(this.eyeLeftGroup, 0.055, true);
                makeRoundEye(this.eyeRightGroup, 0.055, true);
            } else {
                makeRoundEye(this.eyeLeftGroup, 0.058, false);
                makeRoundEye(this.eyeRightGroup, 0.058, false);
            }

            // Sad eyebrows
            if (mood === "sad") {
                for (const side of [-1, 1]) {
                    const brow = new THREE.Mesh(new THREE.CapsuleGeometry(0.013, 0.09, 6, 8), mouthMat);
                    brow.position.set(side * eyeX, eyeY + 0.09, eyeZ + 0.01);
                    brow.rotation.z = Math.PI / 2 - side * 0.32;
                    this.faceGroup.add(brow);
                }
            }

            // Rosy cheeks (skip for robot)
            if (!isRobot && (mood === "happy" || mood === "celebrating" || mood === "overeaten")) {
                for (const side of [-1, 1]) {
                    const cheek = new THREE.Mesh(new THREE.SphereGeometry(0.058, 12, 10), blushMat);
                    cheek.position.set(side * 0.27, this.faceY - 0.03, this.faceZ - 0.02);
                    cheek.scale.set(1.2, 0.8, 0.45);
                    this.faceGroup.add(cheek);
                }
            }

            // Mouth (skip beak area on penguin unless celebrating/sad)
            const mouthY = animal === "penguin" ? this.faceY - 0.14 : this.faceY - 0.11;
            const mouthZ = this.faceZ + (animal === "fox" || animal === "shiba" ? 0.09 : 0.02);

            if (mood === "celebrating") {
                const smile = new THREE.Mesh(new THREE.TorusGeometry(0.075, 0.017, 8, 16, Math.PI), mouthMat);
                smile.position.set(0, mouthY + 0.02, mouthZ);
                smile.rotation.z = Math.PI;
                this.faceGroup.add(smile);
            } else if (mood === "sad") {
                const frown = new THREE.Mesh(new THREE.TorusGeometry(0.07, 0.015, 8, 16, Math.PI), mouthMat);
                frown.position.set(0, mouthY - 0.03, mouthZ);
                this.faceGroup.add(frown);
            } else if (mood === "hungry" || mood === "tired") {
                const oMouth = new THREE.Mesh(new THREE.TorusGeometry(0.035, 0.013, 8, 14), mouthMat);
                oMouth.position.set(0, mouthY, mouthZ);
                this.faceGroup.add(oMouth);
            } else if (animal !== "penguin") {
                const smile = new THREE.Mesh(new THREE.TorusGeometry(0.065, 0.015, 8, 16, Math.PI), mouthMat);
                smile.position.set(0, mouthY + 0.01, mouthZ);
                smile.rotation.z = Math.PI;
                this.faceGroup.add(smile);
            }
        }

        _rebuildProps() {
            const THREE = this.THREE;
            if (!THREE || !this.propGroup || !this.propOrbitGroup) return;

            for (const grp of [this.propGroup, this.propOrbitGroup]) {
                while (grp.children.length > 0) {
                    const c = grp.children.pop();
                    disposeObject3D(c);
                }
            }

            const p = this.state.personality;
            const eyeY = this.state.animal === "frog" ? 0.36 : (this.faceY + 0.06);
            const eyeZ = this.state.animal === "frog" ? 0.36 : (this.faceZ + 0.04);

            if (p === "coach") {
                // Sporty sweatband + chest whistle
                const bandMat = this._mat(0xef4444, { roughness: 0.55 });
                const stripeMat = this._mat(0xf8fafc, { roughness: 0.5 });
                const band = new THREE.Mesh(new THREE.TorusGeometry(0.41, 0.045, 10, 28), bandMat);
                band.rotation.x = Math.PI / 2 - 0.14;
                band.position.set(0, this.hatY - 0.2, 0.02);
                const stripe = new THREE.Mesh(new THREE.TorusGeometry(0.42, 0.014, 8, 28), stripeMat);
                stripe.rotation.x = Math.PI / 2 - 0.14;
                stripe.position.set(0, this.hatY - 0.2, 0.02);
                this.propGroup.add(band, stripe);

                // Whistle on torso orbit group
                const silver = this._mat(0xe2e8f0, { roughness: 0.22, metalness: 0.78 });
                const whistle = new THREE.Mesh(new THREE.CylinderGeometry(0.055, 0.055, 0.11, 14), silver);
                whistle.rotation.z = Math.PI / 2;
                whistle.position.set(0, 0.85, 0.5);
                this.propOrbitGroup.add(whistle);
                return;
            }

            if (p === "scientist") {
                // Smart glasses + glowing cyan holographic data ring
                const frameMat = this._mat(0x38bdf8, { roughness: 0.22, metalness: 0.6, emissive: 0x0284c7, emissiveIntensity: 0.35 });
                const ex = this.state.animal === "frog" ? 0.25 : 0.17;
                for (const side of [-1, 1]) {
                    const lens = new THREE.Mesh(new THREE.TorusGeometry(0.095, 0.015, 8, 20), frameMat);
                    lens.position.set(side * ex, eyeY, eyeZ + 0.02);
                    this.propGroup.add(lens);
                }
                const bridge = new THREE.Mesh(new THREE.CylinderGeometry(0.01, 0.01, ex * 0.9, 8), frameMat);
                bridge.rotation.z = Math.PI / 2;
                bridge.position.set(0, eyeY, eyeZ + 0.02);
                this.propGroup.add(bridge);

                // Orbiting data ring + nodes
                const holo = this._mat(0x22d3ee, { emissive: 0x06b6d4, emissiveIntensity: 0.9, transparent: true, opacity: 0.78 });
                const ring = new THREE.Mesh(new THREE.TorusGeometry(0.76, 0.016, 8, 40), holo);
                ring.rotation.x = Math.PI / 2 - 0.32;
                ring.position.y = 0.85;
                const nodeA = new THREE.Mesh(new THREE.OctahedronGeometry(0.07), holo);
                nodeA.position.set(0.76, 0.85, 0);
                const nodeB = new THREE.Mesh(new THREE.OctahedronGeometry(0.06), holo);
                nodeB.position.set(-0.76, 0.85, 0);
                this.propOrbitGroup.add(ring, nodeA, nodeB);
                return;
            }

            if (p === "strategist") {
                // Tactical comm headset + mic boom
                const dark = this._mat(0x1e293b, { roughness: 0.3, metalness: 0.55 });
                const glow = this._mat(0x818cf8, { emissive: 0x6366f1, emissiveIntensity: 0.85 });
                const arc = new THREE.Mesh(new THREE.TorusGeometry(0.47, 0.028, 10, 24, Math.PI), dark);
                arc.position.set(0, 0.14, 0);
                const pod = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.09, 0.06, 14), dark);
                pod.rotation.z = Math.PI / 2;
                pod.position.set(0.47, 0.14, 0.02);
                const led = new THREE.Mesh(new THREE.SphereGeometry(0.032, 10, 10), glow);
                led.position.set(0.51, 0.14, 0.05);
                const boom = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.28, 8), dark);
                boom.rotation.z = 1.25;
                boom.rotation.y = -0.6;
                boom.position.set(0.36, 0.03, 0.24);
                this.propGroup.add(arc, pod, led, boom);
                return;
            }

            if (p === "witty") {
                // Jaunty tilted cap + crimson bow-tie
                const capMat = this._mat(0x38bdf8, { roughness: 0.4 });
                const brimMat = this._mat(0x0f172a, { roughness: 0.35 });
                const capGrp = new THREE.Group();
                capGrp.position.set(0.12, this.hatY + 0.02, 0.04);
                capGrp.rotation.set(0.05, 0, -0.24);
                const crown = new THREE.Mesh(new THREE.SphereGeometry(0.24, 18, 14, 0, Math.PI * 2, 0, Math.PI / 2), capMat);
                const brim = new THREE.Mesh(new THREE.CylinderGeometry(0.24, 0.24, 0.03, 18), brimMat);
                brim.position.set(0, 0, 0.1);
                brim.scale.set(1, 1, 1.25);
                capGrp.add(crown, brim);
                this.propGroup.add(capGrp);

                const bowMat = this._mat(0xf43f5e, { roughness: 0.35 });
                const knot = new THREE.Mesh(new THREE.SphereGeometry(0.045, 10, 10), bowMat);
                knot.position.set(0, 1.05, 0.45);
                const leftWing = new THREE.Mesh(new THREE.ConeGeometry(0.075, 0.14, 10), bowMat);
                leftWing.rotation.z = -Math.PI / 2;
                leftWing.position.set(-0.08, 1.05, 0.45);
                const rightWing = new THREE.Mesh(new THREE.ConeGeometry(0.075, 0.14, 10), bowMat);
                rightWing.rotation.z = Math.PI / 2;
                rightWing.position.set(0.08, 1.05, 0.45);
                this.propOrbitGroup.add(knot, leftWing, rightWing);
                return;
            }

            if (p === "cheerleader") {
                // Spinning golden star halo
                const gold = this._mat(0xfacc15, { roughness: 0.25, metalness: 0.45, emissive: 0xeab308, emissiveIntensity: 0.45 });
                const halo = new THREE.Mesh(new THREE.TorusGeometry(0.32, 0.028, 10, 28), gold);
                halo.rotation.x = Math.PI / 2;
                halo.position.set(0, this.hatY + 0.24, 0);
                const star = new THREE.Mesh(new THREE.OctahedronGeometry(0.08), gold);
                star.position.set(0, this.hatY + 0.24, 0.32);
                this.propGroup.add(halo, star);
                return;
            }

            if (p === "sarcastic") {
                // Cool dark shades
                const shadeMat = this._mat(0x090d16, { roughness: 0.12, metalness: 0.55 });
                const rimMat = this._mat(0x94a3b8, { roughness: 0.25, metalness: 0.65 });
                const ex = this.state.animal === "frog" ? 0.25 : 0.17;
                for (const side of [-1, 1]) {
                    const glass = new THREE.Mesh(new THREE.BoxGeometry(0.19, 0.11, 0.035), shadeMat);
                    glass.position.set(side * ex, eyeY, eyeZ + 0.03);
                    this.propGroup.add(glass);
                }
                const bar = new THREE.Mesh(new THREE.BoxGeometry(ex * 2.5, 0.025, 0.03), rimMat);
                bar.position.set(0, eyeY + 0.035, eyeZ + 0.03);
                this.propGroup.add(bar);
                return;
            }

            if (p === "zen") {
                // Two glowing jade lotus orbs orbiting
                const jade = this._mat(0x34d399, { roughness: 0.2, emissive: 0x10b981, emissiveIntensity: 0.75 });
                const orb1 = new THREE.Mesh(new THREE.SphereGeometry(0.08, 14, 12), jade);
                orb1.position.set(0.72, 0.92, 0);
                const orb2 = new THREE.Mesh(new THREE.SphereGeometry(0.08, 14, 12), jade);
                orb2.position.set(-0.72, 0.92, 0);
                this.propOrbitGroup.add(orb1, orb2);
            }
        }

        _spawnParticleBurst(color, count = 6) {
            const THREE = this.THREE;
            if (!THREE || !this.particleGroup) return;
            for (let i = 0; i < count; i++) {
                const mat = this._mat(color, {
                    emissive: color,
                    emissiveIntensity: 0.8,
                    transparent: true,
                    opacity: 1,
                });
                const mesh = new THREE.Mesh(new THREE.OctahedronGeometry(0.055), mat);
                const angle = (Math.PI * 2 * i) / count + Math.random() * 0.4;
                const speed = 0.8 + Math.random() * 0.9;
                mesh.position.set(0, 1.0, 0.2);
                this.particleGroup.add(mesh);
                this.particles.push({
                    mesh,
                    vx: Math.cos(angle) * speed,
                    vy: 1.1 + Math.random() * 1.1,
                    vz: Math.sin(angle) * speed * 0.6,
                    life: 0,
                    maxLife: 0.75 + Math.random() * 0.25,
                });
            }
        }

        _startLoop() {
            if (this.rafId) return;
            this.lastTime = performance.now();
            const tick = (now) => {
                if (this.paused || document.hidden || !this.supported) {
                    this.rafId = null;
                    return;
                }
                const dt = Math.min(0.05, Math.max(0.001, (now - this.lastTime) / 1000));
                this.lastTime = now;
                this._step(dt);
                this.renderer.render(this.scene, this.camera);
                this.rafId = requestAnimationFrame(tick);
            };
            this.rafId = requestAnimationFrame(tick);
        }

        _step(dt) {
            if (!this.characterRoot || !this.pelvisGroup) return;
            this.idleTime += dt;

            // Natural eye blink
            this.blinkTimer -= dt;
            if (this.blinkTimer <= 0) {
                this.blinkProgress += dt * 7.5;
                const scaleY = Math.abs(Math.cos(Math.min(Math.PI, this.blinkProgress)));
                if (this.eyeLeftGroup) this.eyeLeftGroup.scale.y = Math.max(0.12, scaleY);
                if (this.eyeRightGroup) this.eyeRightGroup.scale.y = Math.max(0.12, scaleY);
                if (this.blinkProgress >= Math.PI) {
                    this.blinkProgress = 0;
                    this.blinkTimer = 2.6 + Math.random() * 3.0;
                    if (this.eyeLeftGroup) this.eyeLeftGroup.scale.y = 1;
                    if (this.eyeRightGroup) this.eyeRightGroup.scale.y = 1;
                }
            }

            // Update trick timeline
            let trickY = 0;
            let trickPitch = 0;
            let trickYaw = 0;
            let trickRoll = 0;
            let trickScale = [1, 1, 1];
            let trickArmPose = null;

            if (this.trick) {
                this.trick.elapsed += dt;
                const u = Math.min(1, this.trick.elapsed / this.trick.duration);
                const name = this.trick.name;

                if (name === "backflip") {
                    if (u < 0.16) {
                        const c = u / 0.16;
                        trickScale = [1 + 0.14 * c, 1 - 0.18 * c, 1 + 0.14 * c];
                    } else if (u < 0.86) {
                        const f = (u - 0.16) / 0.7;
                        trickY = Math.sin(f * Math.PI) * 0.74;
                        trickPitch = -f * Math.PI * 2;
                    } else {
                        const l = (u - 0.86) / 0.14;
                        const bounce = Math.sin(l * Math.PI);
                        trickScale = [1 + 0.14 * bounce, 1 - 0.14 * bounce, 1 + 0.14 * bounce];
                    }
                } else if (name === "spin") {
                    trickY = Math.sin(u * Math.PI) * 0.55;
                    trickYaw = u * Math.PI * 4;
                    trickArmPose = -1.6 * Math.sin(u * Math.PI);
                } else if (name === "jumping_jacks") {
                    const reps = Math.sin(u * Math.PI * 4);
                    trickY = Math.max(0, reps) * 0.35;
                    trickArmPose = -1.85 * Math.max(0, reps);
                } else if (name === "scan") {
                    if (this.propOrbitGroup) {
                        this.propOrbitGroup.rotation.y += dt * 7.5;
                        const pulse = 1 + Math.sin(u * Math.PI) * 0.3;
                        this.propOrbitGroup.scale.setScalar(pulse);
                    }
                    trickY = Math.sin(u * Math.PI) * 0.18;
                } else if (name === "zen_float") {
                    trickY = Math.sin(u * Math.PI) * 0.58;
                    trickArmPose = -0.55 * Math.sin(u * Math.PI);
                } else if (name === "pet") {
                    trickY = Math.abs(Math.sin(u * Math.PI * 2)) * 0.32;
                    trickRoll = Math.sin(u * Math.PI * 4) * 0.18;
                }

                if (u >= 1) {
                    this.trick = null;
                    if (this.propOrbitGroup) this.propOrbitGroup.scale.setScalar(1);
                }
            }

            // Target body yaw (turn in 3D when walking, face user when stopped)
            const targetYaw = this.motion.walking ? (this.motion.dir >= 0 ? 0.68 : -0.68) : 0;
            this.currentYaw += (targetYaw - this.currentYaw) * Math.min(1, dt * 8.5);
            this.characterRoot.rotation.y = this.currentYaw + trickYaw;

            // Walking vs Idle limb animation
            let bodyY = 0;
            let bodyLean = 0;
            let leftLegRot = 0;
            let rightLegRot = 0;
            let leftArmRotZ = 0;
            let rightArmRotZ = 0;
            let leftArmRotX = 0;
            let rightArmRotX = 0;
            let tailYaw = Math.sin(this.idleTime * 3.2) * 0.18;

            if (this.motion.dragging || this.motion.airborne) {
                const flail = Math.sin(this.idleTime * 16);
                leftLegRot = flail * 0.45;
                rightLegRot = -flail * 0.45;
                leftArmRotZ = -0.7 + flail * 0.25;
                rightArmRotZ = 0.7 - flail * 0.25;
                bodyY = 0.08;
            } else if (this.motion.walking) {
                this.walkPhase += dt * (8.5 + (this.motion.speedRatio || 0.7) * 3.5);
                const stride = Math.sin(this.walkPhase);
                bodyY = Math.abs(Math.cos(this.walkPhase)) * 0.09;
                bodyLean = 0.1;
                leftLegRot = stride * 0.62;
                rightLegRot = -stride * 0.62;
                leftArmRotX = -stride * 0.55;
                rightArmRotX = stride * 0.55;
                tailYaw = Math.sin(this.walkPhase * 1.2) * 0.32;
            } else {
                // Mood-aware idle motion
                const m = this.state.mood;
                if (m === "celebrating") {
                    bodyY = Math.abs(Math.sin(this.idleTime * 5.0)) * 0.16;
                    leftArmRotZ = -0.9 - Math.sin(this.idleTime * 7) * 0.35;
                    rightArmRotZ = 0.9 + Math.sin(this.idleTime * 7) * 0.35;
                    tailYaw = Math.sin(this.idleTime * 7) * 0.35;
                } else if (m === "tired") {
                    bodyY = Math.sin(this.idleTime * 1.6) * 0.025;
                    bodyLean = 0.08;
                } else if (m === "overwhelmed") {
                    this.characterRoot.position.x = Math.sin(this.idleTime * 24) * 0.02;
                    bodyY = Math.sin(this.idleTime * 3.5) * 0.03;
                } else if (m === "sad") {
                    bodyY = -0.03 + Math.sin(this.idleTime * 2) * 0.02;
                    bodyLean = 0.12;
                } else {
                    bodyY = Math.sin(this.idleTime * 2.6) * 0.04;
                    leftArmRotZ = Math.sin(this.idleTime * 2.6) * 0.08;
                    rightArmRotZ = -Math.sin(this.idleTime * 2.6) * 0.08;
                }
                if (m !== "overwhelmed") {
                    this.characterRoot.position.x = 0;
                }
            }

            if (trickArmPose !== null) {
                leftArmRotZ = trickArmPose;
                rightArmRotZ = -trickArmPose;
            }

            this.characterRoot.position.y = bodyY + trickY;
            this.pelvisGroup.rotation.x = bodyLean + trickPitch;
            this.pelvisGroup.rotation.z = trickRoll;
            this.pelvisGroup.scale.set(
                (this.state.mood === "overeaten" ? 1.12 : 1) * trickScale[0],
                (this.state.mood === "overeaten" ? 0.95 : 1) * trickScale[1],
                (this.state.mood === "overeaten" ? 1.12 : 1) * trickScale[2]
            );

            this.leftLegPivot.rotation.x = leftLegRot;
            this.rightLegPivot.rotation.x = rightLegRot;
            this.leftArmPivot.rotation.z = leftArmRotZ;
            this.rightArmPivot.rotation.z = rightArmRotZ;
            this.leftArmPivot.rotation.x = leftArmRotX;
            this.rightArmPivot.rotation.x = rightArmRotX;
            this.tailPivot.rotation.y = tailYaw;

            // Subtle cursor look tracking when idle
            const targetLX = this.motion.walking ? 0 : Math.max(-0.35, Math.min(0.35, this.motion.lookX || 0));
            const targetLY = this.motion.walking ? 0 : Math.max(-0.22, Math.min(0.22, this.motion.lookY || 0));
            this.currentLookX += (targetLX - this.currentLookX) * Math.min(1, dt * 6);
            this.currentLookY += (targetLY - this.currentLookY) * Math.min(1, dt * 6);
            this.headPivot.rotation.y = this.currentLookX;
            this.headPivot.rotation.x = this.currentLookY + (this.state.mood === "sad" || this.state.mood === "tired" ? 0.12 : 0);

            // Orbiting personality props
            if (this.propOrbitGroup && (!this.trick || this.trick.name !== "scan")) {
                if (this.state.personality === "scientist" || this.state.personality === "zen") {
                    this.propOrbitGroup.rotation.y += dt * (this.state.personality === "scientist" ? 1.3 : 0.75);
                }
            }
            if (this.state.personality === "cheerleader" && this.propGroup) {
                this.propGroup.rotation.y = Math.sin(this.idleTime * 1.8) * 0.25;
            }

            // Dynamic shadow under feet
            if (this.shadowMesh) {
                const heightFactor = Math.max(0.25, 1 - (bodyY + trickY) * 0.45);
                this.shadowMesh.scale.setScalar(heightFactor);
                this.shadowMesh.material.opacity = 0.34 * heightFactor;
            }

            // Step floating burst particles
            for (let i = this.particles.length - 1; i >= 0; i--) {
                const pt = this.particles[i];
                pt.life += dt;
                if (pt.life >= pt.maxLife) {
                    this.particleGroup.remove(pt.mesh);
                    disposeObject3D(pt.mesh);
                    this.particles.splice(i, 1);
                    continue;
                }
                pt.vy -= 2.2 * dt;
                pt.mesh.position.x += pt.vx * dt;
                pt.mesh.position.y += pt.vy * dt;
                pt.mesh.position.z += pt.vz * dt;
                pt.mesh.rotation.y += dt * 4;
                pt.mesh.material.opacity = Math.max(0, 1 - pt.life / pt.maxLife);
            }
        }
    }

    window.Companion3D = {
        create(canvas) {
            return new Companion3DController(canvas);
        },
    };
})();
