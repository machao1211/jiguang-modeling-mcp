require 'tmpdir'
require_relative 'su_views'

module Geom
  Point3d = Struct.new(:x, :y, :z) do
    def vector_to(other)
      Vector3d.new(*other.to_a.zip(to_a).map { |finish, start| finish - start })
    end
  end

  Vector3d = Struct.new(:x, :y, :z) do
    def valid?
      to_a.any? { |value| value.abs > 1e-10 }
    end

    def parallel?(other)
      cross = [y * other.z - z * other.y, z * other.x - x * other.z, x * other.y - y * other.x]
      cross.all? { |value| value.abs < 1e-10 }
    end
  end

  class BoundingBox
    def initialize(*points)
      @points = points
    end

    def add(box)
      @points.concat([box.min, box.max])
    end

    def empty?
      @points.empty?
    end

    def min
      Point3d.new(*@points.map(&:to_a).transpose.map(&:min))
    end

    def max
      Point3d.new(*@points.map(&:to_a).transpose.map(&:max))
    end

    def center
      Point3d.new(*min.to_a.zip(max.to_a).map { |lo, hi| (lo + hi) / 2.0 })
    end
  end

  class Transformation
    def initialize(&operation)
      @operation = operation
    end

    def apply(point)
      Point3d.new(*@operation.call(*point.to_a))
    end

    def *(other)
      Transformation.new { |*coords| apply(other.apply(Point3d.new(*coords))).to_a }
    end

    def self.translation(delta)
      new { |x, y, z| [x + delta.x, y + delta.y, z + delta.z] }
    end

    def self.scaling(sx, sy, sz)
      new { |x, y, z| [x * sx, y * sy, z * sz] }
    end

    def self.rotation(origin, axis, angle)
      raise '测试只支持绕原点 Z 轴旋转' unless origin == ORIGIN && axis == Z_AXIS
      cosine = Math.cos(angle)
      sine = Math.sin(angle)
      new { |x, y, z| [x * cosine - y * sine, x * sine + y * cosine, z] }
    end
  end
end

ORIGIN = Geom::Point3d.new(0, 0, 0)
Z_AXIS = Geom::Vector3d.new(0, 0, 1)

class Numeric
  def degrees
    self * Math::PI / 180
  end
end

module Sketchup
  class Camera
    attr_accessor :aspect_ratio, :fov, :height
    attr_reader :eye, :target, :up

    def initialize(eye, target, up, perspective = true)
      set(eye, target, up)
      @perspective = perspective
    end

    def set(eye, target, up)
      @eye, @target, @up = eye, target, up
    end

    def perspective?
      @perspective
    end
  end
end

class ViewFixture
  attr_accessor :camera, :reject_write
  attr_reader :captured_camera, :zoomed_ids

  def initialize(camera)
    @camera = camera
  end

  def zoom(entities)
    @zoomed_ids = entities.map(&:entityID)
    bounds = Geom::BoundingBox.new
    entities.each { |entity| bounds.add(entity.bounds) }
    camera.set(Geom::Point3d.new(0, -30, 10), bounds.center, camera.up)
  end

  def write_image(path)
    @captured_camera = camera
    return false if reject_write

    File.binwrite(path, 'PNG fixture') > 0
  end
end

EntityFixture = Struct.new(:entityID, :name, :definition, :bounds) do
  def typename
    'ComponentInstance'
  end
end

AssetDefinition = Struct.new(:name, :points) do
  def valid?
    true
  end

  def bounds
    Geom::BoundingBox.new(*points)
  end
end

AssetInstance = Struct.new(:definition, :transformation) do
  def valid?
    true
  end

  def bounds
    Geom::BoundingBox.new(*definition.points.map { |point| transformation.apply(point) })
  end
end

class EntitiesFixture < Array
  def add_instance(definition, transform)
    instance = AssetInstance.new(definition, transform)
    push(instance)
    instance
  end
end

class DefinitionsFixture
  attr_reader :paths

  def initialize(definition)
    @definition = definition
    @paths = []
  end

  def load(path)
    @paths << path
    @definition
  end
end

module JGSketchUp
  def self.scene
    { 'session' => 'fixture', 'revision' => 2, 'count' => @model.entities.length }
  end

  def self.page(rows, offset)
    raise '分页无效' unless offset.is_a?(Integer) && offset >= 0
    { 'total' => rows.size, 'offset' => offset, 'items' => rows.drop(offset).first(50) }
  end

  def self.info(entity)
    { 'id' => entity.entityID, 'name' => entity.name }
  end

  def self.cmd_list_tags(_args)
    [{ 'name' => 'Sofa Row' }, { 'name' => 'Chair Row' }]
  end

  def self.cmd_list_materials(_args)
    [{ 'name' => 'MAT_1', 'display_name' => 'Sofa linen' }, { 'name' => 'MAT_2', 'display_name' => 'Chair fabric' }]
  end

  def self.nfc(value)
    value
  end

  def self.holder?(entity)
    !entity.definition.nil?
  end

  def self.vec(value, min, max)
    unless value.is_a?(Array) && value.size == 3 && value.all? { |n| n.is_a?(Numeric) && n.between?(min, max) }
      raise '无效的三维数值'
    end
    value
  end

  def self.point(coords)
    Geom::Point3d.new(*coords.map { |n| n / 25.4 })
  end

  def self.pt_mm(point)
    point.to_a.map { |n| to_mm(n) }
  end

  def self.to_mm(inches)
    (inches * 25.4).round(4)
  end
end

def assert(value, message)
  raise message unless value
end

def assert_error(message)
  yield
rescue RuntimeError => error
  raise "预期错误 #{message}，得到 #{error.message}" unless error.message.include?(message)
else
  raise "预期错误 #{message}"
end

Dir.mktmpdir('jg-su-views-') do |directory|
  box = Geom::BoundingBox.new(Geom::Point3d.new(10, 24, 1), Geom::Point3d.new(20, 30, 5))
  definition = AssetDefinition.new('Sofa as a component', [Geom::Point3d.new(2, 1, 4), Geom::Point3d.new(6, 4, 9)])
  entities = EntitiesFixture.new((1..53).map { |id| EntityFixture.new(id, "Object #{id}", nil, box) })
  entities[0].name = 'SOFA left'
  entities[1].definition = definition
  camera = Sketchup::Camera.new(Geom::Point3d.new(0, -20, 10), ORIGIN, Z_AXIS, false)
  camera.height = 40
  camera.aspect_ratio = 1.25
  view = ViewFixture.new(camera)
  selection = [entities[2]]
  model = Struct.new(:entities, :active_view, :selection, :definitions)
                .new(entities, view, selection, DefinitionsFixture.new(definition))
  JGSketchUp.instance_variable_set(:@model, model)
  JGSketchUp.instance_variable_set(:@dir, directory)

  scene = JGSketchUp.scene_info({})
  assert(scene['session'] == 'fixture' && scene['revision'] == 2, '缺少场景基本信息')
  assert(scene['entities']['total'] == 53 && scene['entities']['items'].size == 50, '场景分页错误')
  assert(scene['camera'] == { 'eye_mm' => [0, -508, 254], 'target_mm' => [0, 0, 0], 'up' => [0, 0, 1],
                              'perspective' => false, 'height_mm' => 1016 }, '相机单位或投影有误')
  search = JGSketchUp.scene_info('keyword' => ' sOfA ')
  assert(search['entities']['items'].map { |row| row['id'] } == [1, 2], '搜索应匹配实例和组件定义名')
  assert(search['tags']['total'] == 1 && search['materials']['total'] == 1, '标签或材质过滤有误')
  after_first = JGSketchUp.scene_info('keyword' => 'sofa', 'offset' => 1)
  assert(after_first['entities']['items'].map { |row| row['id'] } == [2], '搜索应在分页前应用')

  original = { 'id' => 'a' * 32 }
  assert(JGSketchUp.capture_viewport(original), '当前视角截图失败')
  assert(File.size?(File.join(directory, 'a' * 32 + '.png')), '截图文件缺失')
  assert(view.captured_camera.equal?(camera), '默认截图改变了视角')
  assert_error('截图已存在') { JGSketchUp.capture_viewport(original) }
  assert_error('截图编号无效') { JGSketchUp.capture_viewport('id' => '../outside') }

  pose = { 'id' => 'b' * 32, 'eye_mm' => [150, 220, 300], 'target_mm' => [0, 0, 0], 'up' => [0, 0, 1] }
  JGSketchUp.capture_viewport(pose)
  captured = view.captured_camera
  assert(JGSketchUp.pt_mm(captured.eye) == pose['eye_mm'] && captured.target == ORIGIN, '截图遗漏指定视角')
  assert(!captured.perspective? && captured.height == 40 && captured.aspect_ratio == 1.25, '投影尺寸被改变')
  assert(view.camera.equal?(camera) && model.selection == [entities[2]], '截图后未保留原相机和选区')
  assert_error('向上方向无效') do
    JGSketchUp.capture_viewport('id' => 'c' * 32, 'eye_mm' => [0, 0, 10], 'target_mm' => [0, 0, 0], 'up' => [0, 0, 1])
  end
  assert_error('未找到全部顶层对象') { JGSketchUp.capture_viewport('id' => 'c' * 32, 'entity_ids' => [1, 99]) }
  JGSketchUp.capture_viewport('id' => 'c' * 32, 'entity_ids' => [2], 'eye_mm' => [150, 220, 300])
  assert(view.captured_camera.target == box.center, '指定眼位时应以对象中心作为默认目标')

  view.reject_write = true
  assert_error('未生成截图') { JGSketchUp.capture_viewport('id' => 'd' * 32, 'entity_ids' => [1, 2]) }
  assert(view.zoomed_ids == [1, 2] && view.captured_camera.target == box.center, '未正确聚焦顶层对象')
  assert(view.camera.equal?(camera) && model.selection == [entities[2]], '截图失败后未保留原相机和选区')

  asset = File.join(directory, '家具.SKP')
  File.binwrite(asset, 'asset fixture')
  input_path = File::ALT_SEPARATOR ? asset.tr('/', File::ALT_SEPARATOR) : asset
  origin = [254, 508, 762]
  instance = JGSketchUp.import_asset('path' => input_path, 'position_mm' => origin, 'scale' => 2, 'yaw_deg' => 90)
  bounds = instance.bounds
  assert(entities.last.equal?(instance), '未将素材作为顶层组件插入')
  assert(JGSketchUp.pt_mm(bounds.center).first(2) == origin.first(2) && JGSketchUp.to_mm(bounds.min.z) == origin.last,
         '旋转缩放后的底面中心未对齐')
  assert(JGSketchUp.pt_mm(bounds.max) == [330.2, 609.6, 1016], '素材旋转缩放后世界尺寸错误')

  invalid_inputs = ['relative.skp', '//host/share/asset.skp', File.join(directory, 'bad.zip'), File.join(directory, 'missing.skp')]
  invalid_inputs << File.join(directory, 'directory.skp')
  Dir.mkdir(invalid_inputs.last)
  invalid_inputs.each do |path|
    assert_error('本机普通 .skp') { JGSketchUp.import_asset('path' => path, 'position_mm' => origin) }
  end
  assert_error('缩放倍率无效') { JGSketchUp.import_asset('path' => asset, 'position_mm' => origin, 'scale' => 0) }
  assert_error('角度无效') { JGSketchUp.import_asset('path' => asset, 'position_mm' => origin, 'yaw_deg' => Float::INFINITY) }
  assert(model.definitions.paths == [File.expand_path(asset)] && entities.size == 54, '无效素材请求产生了模型写入')
end

puts 'SketchUp scene, capture and import checks passed.'
