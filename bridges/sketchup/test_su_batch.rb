# Run the packaged write path with a disposable in-memory document.
require 'json'
require 'securerandom'

plugin = File.join(ARGV.fetch(0), 'su-mcp', 'plugin', 'jg_su')
require File.join(plugin, 'operations')
require File.join(plugin, 'su_batch')

module Geom
  Point3d = Struct.new(:x, :y, :z)
end

module Sketchup
  class Group
    attr_reader :entityID, :entities
    attr_accessor :name

    def initialize(parent)
      @parent = parent
      @entityID = object_id
      @entities = Items.new
    end

    def valid? = @parent.include?(self)
    def locked? = false
    def erase! = @parent.delete(self)
    def bounds = @entities
  end
end

class Items < Array
  def add_group
    group = Sketchup::Group.new(self)
    self << group
    group
  end

  def add_line(a, b)
    self << [a, b]
    last
  end
end

class Document
  attr_reader :entities, :aborts
  def initialize
    @entities = Items.new
    @aborts = 0
  end

  def active_layer = 1
  def layers = [1]
  def start_operation(*) = @snapshot = entities.dup
  def commit_operation = true
  def abort_operation
    @aborts += 1
    @entities.replace(@snapshot)
    true
  end
end

module JGSketchUp
  @model = Document.new
  @session = 'offline'
  @revision = 4
  def self.changed = @revision += 1
  def self.scene = { 'revision' => @revision, 'editing' => false, 'idle' => true }
  def self.info(group) = { 'id' => group.entityID, 'name' => group.name }

  def self.draw(code, key = '')
    write('action' => 'exec_ruby', 'revision' => @revision, 'expires' => Time.now.to_f + 5,
          'args' => { 'code' => code, 'name' => '测试构件', 'replace_key' => key })
  end

  def self.assert_rollback(code, key)
    start = @model.entities.dup
    aborts = @model.aborts
    begin
      draw(code, key)
      raise 'expected rollback'
    rescue RuntimeError => e
      raise unless e.message.include?('已回滚')
    end
    raise unless @model.entities == start && @model.aborts == aborts + 1
  end

  original = @model.entities.add_group
  code = '6.times { |i| entities.add_line([i.mm, 0, 0], [i.mm, 100.mm, 0]) }'
  first = draw(code)
  raise unless first['committed'] && first['result']['entity_count'] == 6 && first['top_level'] == 2
  key = first.fetch('result').fetch('replace_key')
  assert_rollback(code + '; missing_operation()', key)
  assert_rollback(code, 'invalid')
  next_batch = draw(code.sub('6.times', '4.times'), key)
  raise unless next_batch['result']['replaced'] == [first['result']['created'][0]['id']]
  raise unless @model.entities.last.entities.size == 4 && @model.entities.size == 2
  assert_rollback(code, key)
  changed
  assert_rollback(code, next_batch['result']['replace_key'])
  raise unless @model.entities.first == original
  puts 'Batch commit, rollback, replacement and original-geometry checks passed.'
end
