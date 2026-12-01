(function (global) {
  "use strict";
  /* Globe D: independent renderer. ES5 + Three.js r126 / WebGL1. */
  var D = { renderer:null, scene:null, camera:null, root:null, ocean:null, countryLayer:null,
    regionLayer:null, raycaster:null, pointer:null, selectedCountry:null, selectedRegion:null,
    countries:[], countryMeshes:[], regionMeshes:[], drag:null, down:null, onSelect:null,
    container:null, frame:0, disposed:false };
  var R = 1.0, LAND = [0x5b91b6,0x6e9a86,0xb18a78,0xb4a06e,0x8c86ae,0x5b9b9b];
  function vec(lon,lat,r) {
    var a=lon*Math.PI/180, b=lat*Math.PI/180, c=Math.cos(b);
    return new THREE.Vector3(r*c*Math.sin(a), r*Math.sin(b), r*c*Math.cos(a));
  }
  function unwrap(ring) {
    if (!ring || ring.length<3) return [];
    var out=[], prev=ring[0][0], shift=0;
    for(var i=0;i<ring.length;i++){
      var lon=ring[i][0];
      while(lon+shift-prev>180) shift-=360;
      while(lon+shift-prev< -180) shift+=360;
      out.push([lon+shift,ring[i][1]]); prev=lon+shift;
    }
    return out;
  }
  function polygonMesh(poly, color, feature, level) {
    if(!poly || !poly.length || !poly[0] || poly[0].length<4) return null;
    var contour=unwrap(poly[0]), holes=[], flat=[], i,j;
    for(i=0;i<contour.length-1;i++) flat.push(new THREE.Vector2(contour[i][0],contour[i][1]));
    for(i=1;i<poly.length;i++){
      var h=unwrap(poly[i]), hh=[];
      for(j=0;j<h.length-1;j++) hh.push(new THREE.Vector2(h[j][0],h[j][1]));
      if(hh.length>=3){holes.push(hh);flat=flat.concat(hh);}
    }
    if(flat.length<3) return null;
    var tris=THREE.ShapeUtils.triangulateShape(
      flat.slice(0,contour.length-1),
      holes
    );
    if(!tris || !tris.length) return null;
    var pos=[], idx=[];
    for(i=0;i<flat.length;i++){
      var p=vec(flat[i].x,flat[i].y,level==='region'?R+0.004:R+0.002);
      pos.push(p.x,p.y,p.z);
    }
    for(i=0;i<tris.length;i++) idx.push(tris[i][0],tris[i][1],tris[i][2]);
    var geo=new THREE.BufferGeometry();
    geo.setAttribute('position',new THREE.Float32BufferAttribute(pos,3));
    geo.setIndex(idx); geo.computeVertexNormals();
    var mat=new THREE.MeshPhongMaterial({color:color,side:THREE.DoubleSide,shininess:2});
    var mesh=new THREE.Mesh(geo,mat);
    mesh.userData={feature:feature,level:level,baseColor:color};
    return mesh;
  }
  function featurePolygons(f) {
    if(!f || !f.geometry) return [];
    if(f.geometry.type==='Polygon') return [f.geometry.coordinates];
    if(f.geometry.type==='MultiPolygon') return f.geometry.coordinates;
    return [];
  }
  function featureGroup(f, color, level) {
    var g=new THREE.Group(), polys=featurePolygons(f), made=0;
    for(var i=0;i<polys.length;i++){
      var m=polygonMesh(polys[i],color,f,level);
      if(m){g.add(m);made++;}
    }
    g.userData.feature=f; g.userData.level=level; g.userData.valid=made>0;
    return g;
  }
  function addBoundaries(layer, features, color) {
    var pts=[], f,i,p,r,j, ring, v;
    for(i=0;i<features.length;i++){
      f=features[i]; var polys=featurePolygons(f);
      for(p=0;p<polys.length;p++) for(r=0;r<polys[p].length;r++){
        ring=unwrap(polys[p][r]);
        for(j=0;j<ring.length-1;j++){
          v=vec(ring[j][0],ring[j][1],R+0.003); pts.push(v.x,v.y,v.z);
          v=vec(ring[j+1][0],ring[j+1][1],R+0.003); pts.push(v.x,v.y,v.z);
        }
      }
    }
    if(!pts.length) return;
    var geo=new THREE.BufferGeometry();
    geo.setAttribute('position',new THREE.Float32BufferAttribute(pts,3));
    var line=new THREE.LineSegments(geo,new THREE.LineBasicMaterial({color:color,transparent:true,opacity:.72}));
    line.raycast=function(){}; /* مرزها تزئینی‌اند؛ مانع انتخاب سطح نشوند */
    layer.add(line);
  }
  function clearLayer(layer) {
    while(layer.children.length){
      var o=layer.children.pop();
      if(o.geometry)o.geometry.dispose();
      if(o.material){if(o.material.length){for(var i=0;i<o.material.length;i++)o.material[i].dispose();}else o.material.dispose();}
    }
  }
  function colorFor(i){return LAND[i%LAND.length];}
  function drawCountries(gj) {
    clearLayer(D.countryLayer); D.countries=gj.features||[]; D.countryMeshes=[];
    var boundary=[];
    for(var i=0;i<D.countries.length;i++){
      var f=D.countries[i], group=featureGroup(f,colorFor(i),'country');
      if(!group.userData.valid) continue;
      D.countryLayer.add(group); D.countryMeshes.push(group); boundary.push(f);
    }
    addBoundaries(D.countryLayer,boundary,0x243b4d);
  }
  function selectFeature(group, selectedColor) {
    var list=group.children;
    for(var i=0;i<list.length;i++){
      var m=list[i];
      if(m.isMesh) m.material.color.setHex(selectedColor);
    }
  }
  function restoreGroup(group) {
    var list=group.children;
    for(var i=0;i<list.length;i++) if(list[i].isMesh) list[i].material.color.setHex(list[i].userData.baseColor);
  }
  function setSelected(group, color) {
    if(D._selectedGroup) restoreGroup(D._selectedGroup);
    D._selectedGroup=group;
    if(group) selectFeature(group,color);
  }
  function findISO(f) {
    var p=f && f.properties || {};
    return p.ISO_A3 || p.ADM0_A3 || p.SOV_A3 || p.iso_a3 || null;
  }
  function loadRegions(group) {
    if(D.selectedCountry && D.selectedCountry!==group) D.selectedCountry.visible=true;
    clearLayer(D.regionLayer); D.regionMeshes=[]; D.selectedRegion=null;
    var f=group.userData.feature, iso=findISO(f);
    if(!iso || iso==='-99') return;
    var req=new XMLHttpRequest();
    req.open('GET','../data/provinces/'+encodeURIComponent(iso)+'.json',true);
    req.onreadystatechange=function(){
      if(req.readyState!==4 || req.status<200 || req.status>=300) return;
      var gj; try{gj=JSON.parse(req.responseText);}catch(e){return;}
      if(D.selectedCountry!==group) return;
      var fs=gj.features||[], edge=[];
      for(var i=0;i<fs.length;i++){
        var g=featureGroup(fs[i],0x6b9f9b,'region');
        if(!g.userData.valid) continue;
        D.regionLayer.add(g); D.regionMeshes.push(g); edge.push(fs[i]);
      }
      addBoundaries(D.regionLayer,edge,0x183f48);
      if(D.regionMeshes.length) group.visible=false;
    };
    req.send(null);
  }
  function select(group) {
    if(!group) return;
    var level=group.userData.level;
    if(level==='country'){
      D.selectedCountry=group;
      group.visible=true;
      setSelected(group,0xe6a45c);
      clearLayer(D.regionLayer); D.regionMeshes=[];
      loadRegions(group);
    } else {
      D.selectedRegion=group;
      setSelected(group,0xf2a34a);
    }
    if(D.onSelect) D.onSelect(group.userData.feature,level);
  }
  function pointerDown(e){
    D.down={x:e.clientX,y:e.clientY,moved:false};
    D.drag={x:e.clientX,y:e.clientY,rx:D.root.rotation.x,ry:D.root.rotation.y};
  }
  function pointerMove(e){
    if(!D.drag)return;
    var dx=e.clientX-D.drag.x,dy=e.clientY-D.drag.y;
    if(Math.abs(dx)+Math.abs(dy)>4) D.down.moved=true;
    D.root.rotation.y=D.drag.ry+dx*.005;
    D.root.rotation.x=Math.max(-1.35,Math.min(1.35,D.drag.rx+dy*.005));
  }
  function pointerUp(e){
    if(!D.down)return;
    var moved=D.down.moved; D.drag=null;
    if(!moved){
      var rect=D.renderer.domElement.getBoundingClientRect();
      D.pointer.x=((e.clientX-rect.left)/rect.width)*2-1;
      D.pointer.y=-((e.clientY-rect.top)/rect.height)*2+1;
      D.raycaster.setFromCamera(D.pointer,D.camera);
      var hits=[], group=null, obj=null;
      if(D.regionMeshes.length){
        hits=D.raycaster.intersectObjects(D.regionLayer.children,true);
      }
      if(!hits.length){
        hits=D.raycaster.intersectObjects(D.countryLayer.children,true);
      }
      if(hits.length){
        obj=hits[0].object; group=obj.parent;
        while(group && !group.userData.level) group=group.parent;
        if(group) select(group);
      }
    }
    D.down=null;
  }
  function resize(){
    if(!D.renderer || !D.container)return;
    var w=Math.max(1,D.container.clientWidth),h=Math.max(1,D.container.clientHeight);
    D.camera.aspect=w/h; D.camera.updateProjectionMatrix(); D.renderer.setSize(w,h,false);
  }
  function animate(){
    if(D.disposed)return;
    D.frame=requestAnimationFrame(animate);
    D.renderer.render(D.scene,D.camera);
  }
  D.init=function(container, options){
    options=options||{}; D.container=typeof container==='string'?document.getElementById(container):container;
    if(!D.container || !global.THREE) return false;
    try{
      D.scene=new THREE.Scene();
      D.camera=new THREE.PerspectiveCamera(38,1,.1,100);
      D.camera.position.set(0,0,3.35);
      D.renderer=new THREE.WebGLRenderer({antialias:false,alpha:true,powerPreference:'low-power'});
      D.renderer.setPixelRatio(1);
      D.container.innerHTML=''; D.container.appendChild(D.renderer.domElement);
      D.renderer.domElement.style.width='100%'; D.renderer.domElement.style.height='100%';
      D.renderer.domElement.style.display='block'; D.renderer.domElement.style.touchAction='none';
      D.root=new THREE.Group(); D.scene.add(D.root);
      D.root.rotation.y=-.78;
      D.ocean=new THREE.Mesh(new THREE.SphereGeometry(R,40,28),new THREE.MeshPhongMaterial({color:0x07517e,shininess:18,specular:0x153b56}));
      D.root.add(D.ocean);
      D.countryLayer=new THREE.Group(); D.regionLayer=new THREE.Group();
      D.root.add(D.countryLayer); D.root.add(D.regionLayer);
      D.scene.add(new THREE.AmbientLight(0x9bb7cc,.78));
      var sun=new THREE.DirectionalLight(0xffffff,.82); sun.position.set(-3,2,4); D.scene.add(sun);
      D.raycaster=new THREE.Raycaster(); D.pointer=new THREE.Vector2();
      D.renderer.domElement.addEventListener('pointerdown',pointerDown,false);
      global.addEventListener('pointermove',pointerMove,false);
      global.addEventListener('pointerup',pointerUp,false);
      global.addEventListener('resize',resize,false);
      resize(); animate();
      if(options.dataUrl) D.load(options.dataUrl);
      return true;
    }catch(err){
      if(D.container) D.container.innerHTML='<div style="color:#ffb6a8;padding:20px">Globe D error: '+String(err.message||err)+'</div>';
      return false;
    }
  };
  D.load=function(url){
    var req=new XMLHttpRequest(); req.open('GET',url,true);
    req.onreadystatechange=function(){
      if(req.readyState!==4 || req.status<200 || req.status>=300)return;
      try{drawCountries(JSON.parse(req.responseText));}catch(e){}
    }; req.send(null);
  };
  D.destroy=function(){
    D.disposed=true; if(D.frame)cancelAnimationFrame(D.frame);
    global.removeEventListener('pointermove',pointerMove,false);
    global.removeEventListener('pointerup',pointerUp,false);
    global.removeEventListener('resize',resize,false);
    if(D.renderer)D.renderer.dispose();
    if(D.container)D.container.innerHTML='';
  };
  global.GlobeD=D;
}(window));
