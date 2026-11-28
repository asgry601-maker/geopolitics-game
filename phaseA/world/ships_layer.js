/* ShipsLayer: لایه مستقل نمایش کشتی‌های باری غیرنظامی | Three.js r126 | ES5 */
(function (global) {
  'use strict';
  var ALT=0.018, SCALE=4.0, LIMIT=12, shared=null;
  var v1=null,v2=null,v3=null,m4=null;
  function getShared(T) {
    if(shared)return shared;
    shared={
      hull:new T.BoxGeometry(0.7,0.16,2.0), deck:new T.BoxGeometry(0.6,0.05,1.8),
      cabin:new T.BoxGeometry(0.5,0.24,0.45), box:new T.BoxGeometry(0.22,0.1,0.36),
      nose:new T.ConeGeometry(0.28,0.4,6),
      hullMat:new T.MeshBasicMaterial({color:0x1a2a3a}),
      deckMat:new T.MeshBasicMaterial({color:0x6b7d8f}),
      cabinMat:new T.MeshBasicMaterial({color:0xd8dde3}),
      boxMats:[new T.MeshBasicMaterial({color:0xc0392b}),new T.MeshBasicMaterial({color:0x27ae60}),
        new T.MeshBasicMaterial({color:0x2980b9}),new T.MeshBasicMaterial({color:0xe67e22})],
      noseMat:new T.MeshBasicMaterial({color:0x1a2a3a})
    };return shared;
  }
  function makeShip(T) {
    var a=getShared(T),g=new T.Group(),m,i;
    g.add(new T.Mesh(a.hull,a.hullMat));
    m=new T.Mesh(a.deck,a.deckMat);m.position.y=0.11;g.add(m);
    m=new T.Mesh(a.cabin,a.cabinMat);m.position.set(0,0.25,-0.7);g.add(m);
    var p=[[-0.2,0.17,-0.15],[0.2,0.17,-0.15],[-0.2,0.17,0.25],[0.2,0.17,0.25],[0,0.17,0.65]];
    for(i=0;i<p.length;i++){m=new T.Mesh(a.box,a.boxMats[i%a.boxMats.length]);m.position.set(p[i][0],p[i][1],p[i][2]);g.add(m);}
    m=new T.Mesh(a.nose,a.noseMat);m.rotation.x=Math.PI/2;m.position.set(0,0.02,1.2);g.add(m);
    return g;
  }
  function releaseShared(){
    var k,i,x;if(!shared)return;
    for(k in shared)if(Object.prototype.hasOwnProperty.call(shared,k)){
      x=shared[k];if(Object.prototype.toString.call(x)==='[object Array]'){for(i=0;i<x.length;i++)if(x[i]&&x[i].dispose)x[i].dispose();}
      else if(x&&x.dispose)x.dispose();
    }shared=null;
  }
  function esc(x){return String(x==null?'':x).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}
  function nextPoint(r,lat,lon){
    var route=r.route,i,best=-1,scoreBest=Infinity,p,dl,do_,score;
    if(r.statusText==='در مسیر بازگشت'&&r.reverseRoute&&r.reverseRoute.length>1)route=r.reverseRoute;
    if(!route||route.length<2)return null;
    if(r.nextLat!=null&&(r.nextLon!=null||r.nextLng!=null))return{lat:r.nextLat,lon:r.nextLon!=null?r.nextLon:r.nextLng};
    if(r.routeIndex!=null&&route[r.routeIndex+1])return route[r.routeIndex+1];
    for(i=0;i<route.length;i++){
      p=route[i];if(!p||p.lat==null||(p.lon==null&&p.lng==null))continue;
      dl=Number(p.lat)-lat;do_=Number(p.lon!=null?p.lon:p.lng)-lon;
      while(do_>180)do_-=360;while(do_<-180)do_+=360;
      score=dl*dl+do_*do_*Math.pow(Math.cos(lat*Math.PI/180),2);
      if(score<scoreBest){scoreBest=score;best=i;}
    }
    if(best<0)return null;
    return best<route.length-1?route[best+1]:(route[best-1]||null);
  }
  var api={
    _globe:null,_THREE:null,_group:null,_ships:{},_visible:false,_tooltip:null,_ray:null,_pointer:null,_bound:false,
    init:function(globe,T){
      if(!globe||!T)throw new Error('ShipsLayer.init: globe و THREE لازم است.');
      if(this._globe)this.dispose();
      this._globe=globe;this._THREE=T;this._group=new T.Group();this._group.name='ships_layer';this._group.visible=false;
      globe.scene().add(this._group);v1=new T.Vector3();v2=new T.Vector3();v3=new T.Vector3();m4=new T.Matrix4();
      this._ray=new T.Raycaster();this._pointer=new T.Vector2();this._makeTooltip();this._bind();return this;
    },
    setShips:function(data){
      var list=(data||[]).slice(0,LIMIT),seen={},i,r,id,key,g;
      if(!this._globe||!this._THREE)return;
      for(i=0;i<list.length;i++){r=list[i];if(!r)continue;id=r.id||r.shipId||r.ship_id;if(id==null)continue;key=String(id);seen[key]=true;
        if(!this._ships[key]){g=makeShip(this._THREE);g.scale.set(SCALE,SCALE,SCALE);g.userData.shipId=key;this._group.add(g);this._ships[key]={root:g,raw:r};}
        else this._ships[key].raw=r;
      }
      for(key in this._ships)if(Object.prototype.hasOwnProperty.call(this._ships,key)&&!seen[key])this._remove(key);
    },
    setVisible:function(value){this._visible=!!value;if(this._group)this._group.visible=this._visible;if(!this._visible)this._hide();},
    update:function(){
      if(!this._visible||!this._globe)return;
      var cam=this._globe.camera?this._globe.camera():null,dist=cam&&cam.position?cam.position.length():240;
      var zoom=Math.max(0.8,Math.min(1.8,240/Math.max(1,dist)));
      var id,s,r,lat,lon,pos,n,npos,rad,tan,right,forward;
      for(id in this._ships)if(Object.prototype.hasOwnProperty.call(this._ships,id)){
        s=this._ships[id];r=s.raw;if(!r)continue;
        lat=r.lat!=null?r.lat:(r.currentLat!=null?r.currentLat:r.latitude);
        lon=r.lon!=null?r.lon:(r.currentLon!=null?r.currentLon:(r.currentLng!=null?r.currentLng:(r.lng!=null?r.lng:r.longitude)));
        if(lat==null||lon==null||!isFinite(Number(lat))||!isFinite(Number(lon)))continue;
        pos=this._globe.getCoords(Number(lat),Number(lon),ALT);s.root.position.set(pos.x,pos.y,pos.z);
        s.root.scale.set(SCALE*zoom,SCALE*zoom,SCALE*zoom);
        n=nextPoint(r,Number(lat),Number(lon));if(!n||n.lat==null||(n.lon==null&&n.lng==null))continue;
        npos=this._globe.getCoords(Number(n.lat),Number(n.lon!=null?n.lon:n.lng),ALT);
        rad=v2.copy(s.root.position).normalize();tan=v1.set(npos.x,npos.y,npos.z).sub(s.root.position);
        tan.addScaledVector(rad,-tan.dot(rad));if(tan.lengthSq()<1e-10)continue;
        forward=tan.normalize();right=v3.crossVectors(rad,forward).normalize();forward.crossVectors(right,rad).normalize();
        m4.makeBasis(right,rad,forward);s.root.quaternion.setFromRotationMatrix(m4);
      }
    },
    dispose:function(){
      this._unbind();this._clear();
      if(this._tooltip&&this._tooltip.parentNode)this._tooltip.parentNode.removeChild(this._tooltip);
      if(this._group&&this._group.parent)this._group.parent.remove(this._group);
      this._globe=this._THREE=this._group=this._tooltip=this._ray=this._pointer=null;this._visible=false;
      v1=v2=v3=m4=null;releaseShared();
    },
    _remove:function(id){var s=this._ships[id];if(!s)return;if(s.root&&s.root.parent)s.root.parent.remove(s.root);delete this._ships[id];},
    _clear:function(){var id;for(id in this._ships)if(Object.prototype.hasOwnProperty.call(this._ships,id))this._remove(id);},
    _makeTooltip:function(){
      var e=document.createElement('div');e.id='ships-layer-tooltip';
      e.style.cssText='position:fixed;pointer-events:none;display:none;z-index:10000;background:#0e1626;color:#e6ecf7;border:1px solid #33486e;border-radius:8px;padding:8px 10px;font-family:Tahoma,sans-serif;font-size:12px;direction:rtl;line-height:1.6;max-width:260px;';
      document.body.appendChild(e);this._tooltip=e;
    },
    _bind:function(){
      var self=this,dom=this._globe.renderer().domElement;
      this._move=function(ev){
        if(!self._visible||!self._globe)return;var rect=dom.getBoundingClientRect();if(!rect.width||!rect.height)return;
        self._pointer.x=((ev.clientX-rect.left)/rect.width)*2-1;self._pointer.y=-((ev.clientY-rect.top)/rect.height)*2+1;
        self._ray.setFromCamera(self._pointer,self._globe.camera());var roots=[],id;
        for(id in self._ships)if(Object.prototype.hasOwnProperty.call(self._ships,id))roots.push(self._ships[id].root);
        var hits=self._ray.intersectObjects(roots,true);
        if(hits.length){var root=hits[0].object;while(root.parent&&!root.userData.shipId)root=root.parent;self._show(root.userData.shipId,ev.clientX,ev.clientY);}
        else self._hide();
      };
      this._leave=function(){self._hide();};dom.addEventListener('mousemove',this._move);dom.addEventListener('mouseleave',this._leave);this._bound=true;
    },
    _unbind:function(){if(!this._bound||!this._globe)return;var dom=this._globe.renderer().domElement;dom.removeEventListener('mousemove',this._move);dom.removeEventListener('mouseleave',this._leave);this._bound=false;},
    _show:function(id,x,y){
      var s=this._ships[id],r,o,d,c,a,cap,pct,status,unit;if(!s||!s.raw){this._hide();return;}r=s.raw;
      o=r.origin||r.originCountry||r.from||'-';d=r.destination||r.destCountry||r.to||'-';c=r.cargoType||r.cargo_type||r.cargo||'-';
      a=r.cargoAmount!=null?r.cargoAmount:(r.cargo_amount!=null?r.cargo_amount:'-');
      cap=r.cargoCapacity!=null?r.cargoCapacity:(r.capacity!=null?r.capacity:'-');
      pct=r.cargoLoadPercent!=null?r.cargoLoadPercent:(cap!=='-'&&Number(cap)>0&&a!=='-'?Math.round(Number(a)/Number(cap)*100):'-');
      status=r.statusText||r.status||r.voyageState||r.state||'-';unit=r.cargoUnit||'تن';
      this._tooltip.innerHTML='<b>'+esc(id)+'</b><br>مبدأ: '+esc(o)+'<br>مقصد: '+esc(d)+'<br>محموله: '+esc(c)+'<br>مقدار: '+esc(a)+' '+esc(unit)+' / '+esc(cap)+' '+esc(unit)+' ('+esc(pct)+'٪)<br>وضعیت: '+esc(status);
      this._tooltip.style.left=(x+12)+'px';this._tooltip.style.top=(y+12)+'px';this._tooltip.style.display='block';
    },
    _hide:function(){if(this._tooltip)this._tooltip.style.display='none';}
  };
  global.ShipsLayer=api;
})(typeof window!=='undefined'?window:this);
